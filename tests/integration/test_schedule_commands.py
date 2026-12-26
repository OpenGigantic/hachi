"""Schedules outside the gateway: `hachi schedule` and the plain REPL, with a fake model."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime, timedelta
from functools import partialmethod
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from hachi.core.runtime.forgetting import forget_conversations, open_stores
from hachi.jobs.scheduler import Schedule, Scheduler, ScheduleRunner, ScheduleStore
from tests.integration.gateway_restarts import World, set_tier, sql


def _scheduler() -> Scheduler:
    return Scheduler(ScheduleStore(get_hachi_paths().schedules_file))


def _add(name: str, task: str) -> Schedule:
    """Add a schedule that is due now, and again in an hour."""
    past = datetime.now(UTC) - timedelta(hours=1)
    return _scheduler().add(name=name, task=task, kind="interval", interval_seconds=3_600, now=past)


def _hachi(*arguments: str) -> Result:
    return CliRunner().invoke(app, ["schedule", *arguments])


def test_run_due_gives_each_schedule_an_agent_and_a_conversation(world: World) -> None:
    """BB-407: the schedules that were due shared one agent, and so one history."""
    # The prompt names the home folder, whose random name could contain a short word (BB-514).
    first = _add("weather", "Look for a thunderstorm.")
    second = _add("news", "Read the newspaper.")

    ran = _hachi("run-due")

    assert ran.exit_code == 0, ran.output
    assert "Fired 2 schedule(s)" in ran.output
    jobs = [str(messages) for messages in world.model.requests]
    assert len(jobs) == 2
    assert ["thunderstorm" in job for job in jobs] == [True, False]
    assert ["newspaper" in job for job in jobs] == [False, True]
    [run], [other] = (_scheduler().runs(item.schedule_id) for item in (first, second))
    assert run.outcome == other.outcome == "completed"
    titles = dict(sql("SELECT id, title FROM sessions"))
    assert titles == {run.session_id: "weather", other.session_id: "news"}


@pytest.mark.parametrize("command", ["run-now", "run-due"])
def test_a_conversation_deleted_during_its_run_stays_deleted(
    world: World, isolated_hachi_home: Path, command: str
) -> None:
    """BB-731: the end of the run wrote the task down again."""
    schedule = _add("weather", "Look for quixobalt.")
    world.model.hold = threading.Event()

    def _delete_it() -> None:
        while not world.model.requests:
            time.sleep(0.02)
        [(saved_id,)] = sql("SELECT id FROM sessions")
        with open_stores() as stores:
            forget_conversations(stores, [saved_id])
        assert world.model.hold is not None
        world.model.hold.set()

    deleting = threading.Thread(target=_delete_it)
    deleting.start()
    ran = _hachi(command, *([schedule.schedule_id] if command == "run-now" else []))
    deleting.join()

    assert ran.exit_code == 0, ran.output
    files = [path for path in isolated_hachi_home.rglob("*") if path.is_file()]
    named = sorted(path.name for path in files if b"quixobalt" in path.read_bytes().lower())
    assert named == ["schedules.json"]


def test_a_refused_run_says_which_setting_refused_it(world: World, tmp_path: Path) -> None:
    """BB-410 and BB-411: it printed that the task was completed."""
    set_tier("unrestricted", tmp_path)
    call = {
        "name": "run_terminal_command",
        "input": {"command": f"rm {tmp_path / 'a'}", "cwd": str(tmp_path)},
    }
    schedule = _add("cleanup", "CALL " + json.dumps(call))

    ran = _hachi("run-now", schedule.schedule_id)
    shown = _hachi("show", schedule.schedule_id)

    assert ran.exit_code == 1
    assert "completed successfully" not in ran.output
    for output in (ran.output, shown.output):
        assert "refused" in output
        assert "delete_files" in output
        assert "[permissions.ask_before]" in output


def test_a_run_that_fails_stays_due_and_is_recorded(world: World) -> None:
    world.model.fails = True
    schedule = _add("weather", "Look at the sky.")

    ran = _hachi("run-due")

    assert "Fired 0 schedule(s)" in ran.output
    assert "'weather' failed" in ran.output
    [run] = _scheduler().runs(schedule.schedule_id)
    assert run.outcome == "failed"
    assert run.detail
    assert [due.name for due in _scheduler().due()] == ["weather"]


def test_run_now_leaves_a_run_in_progress_alone(world: World) -> None:
    """BB-409: it ran the job a second time next to the gateway."""
    schedule = _add("weather", "Look at the sky.")
    gateway = _scheduler()
    assert gateway.claim(schedule.schedule_id)

    ran = _hachi("run-now", schedule.schedule_id)

    assert ran.exit_code == 1
    assert "running already" in ran.output
    assert world.model.requests == []
    gateway.mark_fired(schedule, datetime.now(UTC))


def test_the_plain_repl_runs_the_schedules_until_it_ends(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It has no gateway, so it looks for due schedules itself."""
    earlier = set(threading.enumerate())  # A runner of the test before can still be ending.
    often = partialmethod(ScheduleRunner.__init__, tick_interval_seconds=0.05)
    monkeypatch.setattr(ScheduleRunner, "__init__", often)
    schedule = _add("weather", "Look at the sky.")

    def _exit_after_the_run(_question: str) -> str:
        deadline = time.monotonic() + 20
        while not _scheduler().list_schedules()[0].run_count and time.monotonic() < deadline:
            threading.Event().wait(0.02)
        return "exit"

    monkeypatch.setattr("hachi.cli.launch.Prompt.ask", _exit_after_the_run)
    ended = CliRunner().invoke(app, ["run", "--repl"])

    assert ended.exit_code == 0, ended.output
    [run] = _scheduler().runs(schedule.schedule_id)
    assert run.outcome == "completed"
    started = set(threading.enumerate()) - earlier
    assert not any(thread.name == "schedule-runner" for thread in started)
