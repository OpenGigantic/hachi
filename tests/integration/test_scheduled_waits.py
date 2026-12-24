"""A scheduled run that waits, from the schedule to the answer after the wake.

All runs of a schedule are saved in one conversation, and each has an agent of its own.
The real scheduler and the real job worker run them, in a real gateway. Only the model is
fake.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partialmethod
from typing import Any

import pytest

from hachi.core.config import get_hachi_paths
from hachi.jobs.scheduler import Schedule, Scheduler, ScheduleRunner, ScheduleStore
from tests.integration.gateway_restarts import COST_OF_A_TURN, Gateway, World, sql
from tests.integration.test_woken_tasks import (
    job_statuses,
    read_file,
    read_run,
    serve,
    wait_for,
    wait_for_status,
)

_DAY = 86_400


@pytest.fixture(autouse=True)
def _ticks_often(monkeypatch: pytest.MonkeyPatch) -> None:
    often = partialmethod(ScheduleRunner.__init__, tick_interval_seconds=0.05)
    monkeypatch.setattr(ScheduleRunner, "__init__", often)


@pytest.fixture
def gateway(world: World) -> Iterator[Gateway]:
    with serve(world) as running:
        yield running


def _suspend_call(**wait: str) -> str:
    """Return a message that lets the fake model suspend its task."""
    wait = {"reason": "Clara has to approve the report", **wait}
    return "CALL " + json.dumps({"name": "core_suspend_workflow", "input": wait})


def _add(task: str, deliver_to: str = "chat") -> Schedule:
    """Add a schedule that is due only when a test runs it."""
    return Scheduler(ScheduleStore(get_hachi_paths().schedules_file)).add(
        name="report", task=task, kind="interval", interval_seconds=_DAY, deliver_to=deliver_to
    )


def _is_idle(gateway: Gateway) -> bool:
    """Return whether no run is in progress, and the last one is recorded."""
    runs = [run for schedule in gateway.runtime.list_schedules() for run in schedule["runs"]]
    has_agent = gateway.runtime._schedules._running is not None
    return not has_agent and all(run["outcome"] != "running" for run in runs)


def _finish_a_run(world: World, gateway: Gateway, task: str) -> Schedule:
    """Add a schedule, do a run that doesn't wait, and return the schedule."""
    schedule = _add(task)
    gateway.runtime.run_schedule_now(schedule.schedule_id)
    wait_for(lambda: len(world.model.requests) == 1, "the run asks the model")
    wait_for(lambda: _is_idle(gateway), "the run has ended")
    return schedule


def _run(gateway: Gateway, schedule: Schedule) -> str:
    """Do a run that waits, and return the id of its task."""
    before = {run["run_id"] for run in _tasks(gateway)}
    assert gateway.runtime.run_schedule_now(schedule.schedule_id)["ok"]
    wait_for(lambda: len(_tasks(gateway)) > len(before), "the run waits")
    wait_for(lambda: _is_idle(gateway), "its agent has ended")
    [task] = [run["run_id"] for run in _tasks(gateway) if run["run_id"] not in before]
    return str(task)


def _tasks(gateway: Gateway) -> list[dict[str, Any]]:
    return list(gateway.http.get("/runs").json()["runs"])


def _wake(gateway: Gateway, task: str, decision: str) -> None:
    body = {"result": {"decision": decision}}
    gateway.http.post(f"/runs/{task}/wake", json=body).raise_for_status()


def _hold_the_model(world: World, gateway: Gateway, task: str) -> threading.Event:
    """Wake a task, and return when its turn waits for the model, which answers on the event."""
    world.model.hold = threading.Event()
    asked = len(world.model.requests)
    _wake(gateway, task, "approved")
    wait_for(lambda: len(world.model.requests) > asked, "the woken task asks the model")
    return world.model.hold


@pytest.mark.parametrize("is_restarted", [False, True], ids=["same gateway", "after a restart"])
def test_a_run_goes_on_with_its_own_task_and_no_other_run(world: World, is_restarted: bool) -> None:
    """BB-721: the model got the messages of every run, or none after another run."""
    schedule = _add(_suspend_call())
    with serve(world) as gateway:
        first, second = (_run(gateway, schedule) for _ in range(2))
        if not is_restarted:
            _check_both(world, gateway, first, second)
    if is_restarted:
        with serve(world) as gateway:
            _check_both(world, gateway, first, second)


def _check_both(world: World, gateway: Gateway, first: str, second: str) -> None:
    for task, decision in ((first, "approved by Clara"), (second, "approved by Bruno")):
        _wake(gateway, task, decision)
        wait_for_status(gateway, task, "completed")

        [asked, woken] = world.model.user_texts()
        assert "core_suspend_workflow" in asked
        assert decision in woken
        assert len(world.model.reply_texts()) == 1


def test_a_run_that_waits_twice_still_knows_its_task(world: World, gateway: Gateway) -> None:
    schedule = _add(_suspend_call())
    first = _run(gateway, schedule)
    second = _run(gateway, schedule)

    _wake(gateway, first, _suspend_call(reason="Bruno has to approve it too"))
    wait_for_status(gateway, first, "completed")
    [again] = {str(run["run_id"]) for run in _tasks(gateway)} - {first, second}
    _wake(gateway, again, "approved by Bruno")
    wait_for_status(gateway, again, "completed")

    [asked, woken, woken_again] = world.model.user_texts()
    assert "Clara has to approve" in asked
    assert "Bruno has to approve it too" in woken
    assert "approved by Bruno" in woken_again


def test_a_woken_run_leaves_no_chat_open(world: World, gateway: Gateway) -> None:
    schedule = _add(_suspend_call())
    task = _run(gateway, schedule)

    _wake(gateway, task, "approved")
    wait_for_status(gateway, task, "completed")

    wait_for(lambda: _is_idle(gateway), "its agent has ended")
    assert gateway.runtime._agents == {}
    assert gateway.plane._connections == {}


def test_a_woken_run_waits_for_the_run_in_progress_and_the_costs_add_up(
    world: World, gateway: Gateway
) -> None:
    """Two agents that save the total of one conversation would undo each other's."""
    schedule = _add(_suspend_call())
    task = _run(gateway, schedule)
    world.model.hold = threading.Event()
    gateway.runtime.run_schedule_now(schedule.schedule_id)
    wait_for(lambda: len(world.model.requests) == 2, "the second run asks the model")

    _wake(gateway, task, "approved")
    wait_for(lambda: job_statuses() == ["pending"], "the woken run waits for its turn")
    assert len(world.model.requests) == 2
    world.model.hold.set()
    wait_for_status(gateway, task, "completed")
    wait_for(lambda: _is_idle(gateway), "its agent has ended")

    [(tokens, cost)] = sql("SELECT total_tokens, total_cost_usd FROM sessions")
    assert tokens == 3 * 2 * world.model.tokens
    assert cost == pytest.approx(3 * COST_OF_A_TURN)
    assert gateway.http.get("/spend/daily").json()["spent_usd"] == pytest.approx(cost)


def test_a_scheduled_run_waits_for_the_woken_run_in_progress(
    world: World, gateway: Gateway
) -> None:
    schedule = _add(_suspend_call())
    task = _run(gateway, schedule)
    release = _hold_the_model(world, gateway, task)

    gateway.runtime.run_schedule_now(schedule.schedule_id)
    threading.Event().wait(0.5)
    assert len(world.model.requests) == 2
    release.set()

    wait_for(lambda: len(world.model.requests) == 3, "the scheduled run starts")
    wait_for(lambda: len(_tasks(gateway)) == 2, "it waits too")
    wait_for(lambda: _is_idle(gateway), "its agent has ended")
    [(tokens,)] = sql("SELECT total_tokens FROM sessions")
    assert tokens == 3 * 2 * world.model.tokens


def test_the_answer_after_the_wake_goes_where_the_schedule_sends_it(
    world: World, gateway: Gateway, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    schedule = _add(_suspend_call(), deliver_to="log")
    task = _run(gateway, schedule)

    _wake(gateway, task, "approved by Clara")
    wait_for_status(gateway, task, "completed")

    delivered = [r.getMessage() for r in caplog.records if "scheduler" in r.name]
    assert any("RESULT" in text and "approved by Clara" in text for text in delivered)


def test_a_run_that_waits_for_a_time_goes_on_after_its_agent_has_ended(
    world: World, gateway: Gateway
) -> None:
    """The agent takes its worker with it."""
    at = datetime.now().astimezone() + timedelta(seconds=2)
    task = _run(gateway, _add(_suspend_call(wait_kind="time", wait_key=at.isoformat())))
    assert gateway.plane.resolve_wake_queue() is not None

    wait_for_status(gateway, task, "completed")

    assert datetime.now(UTC) >= at
    assert len(world.model.user_texts()) == 2


def test_the_stop_button_ends_a_scheduled_run(world: World, gateway: Gateway) -> None:
    """BB-722: the gateway answered that nothing ran."""
    schedule = _add("Write the report.")
    world.model.hold = threading.Event()
    gateway.runtime.run_schedule_now(schedule.schedule_id)
    wait_for(lambda: len(world.model.requests) == 1, "the run asks the model")
    [(chat,)] = sql("SELECT id FROM sessions")

    stopped = gateway.http.post(f"/sessions/{chat}/interrupt").json()

    assert stopped == {"interrupted": True}
    wait_for(lambda: _is_idle(gateway), "the run ends")
    [run] = gateway.runtime.list_schedules()[0]["runs"]
    assert run["outcome"] == "interrupted"


def test_the_stop_button_ends_a_woken_run(world: World, gateway: Gateway) -> None:
    task = _run(gateway, _add(_suspend_call()))
    _hold_the_model(world, gateway, task)
    [(chat,)] = sql("SELECT id FROM sessions")

    assert gateway.http.post(f"/sessions/{chat}/interrupt").json() == {"interrupted": True}

    stopped = wait_for_status(gateway, task, "waiting")
    assert stopped["detail"] == "The task was stopped before it was finished."


@pytest.mark.parametrize("is_woken", [False, True], ids=["first turn", "after a wake"])
def test_a_conversation_deleted_during_a_run_leaves_nothing_of_it(
    world: World, gateway: Gateway, is_woken: bool
) -> None:
    """BB-722: the run went on, and saved what was deleted once more."""
    if is_woken:
        task = _run(gateway, _add(_suspend_call(reason="Clarabella has to approve")))
        release = _hold_the_model(world, gateway, task)
    else:
        schedule = _finish_a_run(world, gateway, "Write to Clarabella.")
        release = world.model.hold = threading.Event()
        gateway.runtime.run_schedule_now(schedule.schedule_id)
        wait_for(lambda: len(world.model.requests) == 2, "the second run asks the model")
    [(chat,)] = sql("SELECT id FROM sessions")

    gateway.http.delete(f"/sessions/{chat}").raise_for_status()

    release.set()
    wait_for(lambda: _is_idle(gateway), "the run ends")
    wait_for(lambda: "running" not in job_statuses(), "the wake has ended")
    assert sql("SELECT id FROM sessions") == []
    assert sql("SELECT id FROM messages") == []
    paths = get_hachi_paths()
    files = [f for folder in (paths.data_dir, paths.state_dir) for f in folder.rglob("*")]
    schedules = {paths.schedules_file}
    assert [f for f in files if b"Clarabella" in read_file(f) and f not in schedules] == []


def test_a_run_of_a_deleted_schedule_does_not_go_on(world: World, gateway: Gateway) -> None:
    schedule = _add(_suspend_call())
    task = _run(gateway, schedule)
    gateway.http.delete(f"/schedules/{schedule.schedule_id}").raise_for_status()

    _wake(gateway, task, "approved")
    wait_for(lambda: read_run(gateway, task)["detail"] != "", "the wake ends")

    assert "schedule was deleted" in read_run(gateway, task)["detail"]
    assert len(world.model.requests) == 1


def test_deleting_the_schedule_stops_its_woken_run(world: World, gateway: Gateway) -> None:
    schedule = _add(_suspend_call())
    task = _run(gateway, schedule)
    _hold_the_model(world, gateway, task)

    gateway.http.delete(f"/schedules/{schedule.schedule_id}").raise_for_status()

    assert "stopped" in wait_for_status(gateway, task, "waiting")["detail"]


def test_a_woken_run_that_the_end_of_hachi_stopped_goes_on_after_the_next_start(
    world: World,
) -> None:
    schedule = _add(_suspend_call())
    with serve(world) as gateway:
        task = _run(gateway, schedule)
        _hold_the_model(world, gateway, task)
        gateway.runtime.shutdown()
        assert read_run(gateway, task)["status"] == "waiting"

    world.model.hold = None
    with serve(world) as gateway:
        _wake(gateway, task, "approved by Clara")
        wait_for_status(gateway, task, "completed")
    assert "core_suspend_workflow" in world.model.user_texts()[0]


def test_a_chat_with_a_schedules_conversation_is_no_run(world: World) -> None:
    """A person can go on with the conversation, and what they start belongs to their chat."""
    with serve(world, token=None) as gateway:
        _finish_a_run(world, gateway, "Write the report.")
        [(saved,)] = sql("SELECT id FROM sessions")
        gateway.call_tool(saved, "core_suspend_workflow", reason="Clara has to approve the order")
        [task] = _tasks(gateway)

        _wake(gateway, task["run_id"], "approved")
        wait_for_status(gateway, task["run_id"], "completed")

    assert len(world.model.user_texts()) == 3
