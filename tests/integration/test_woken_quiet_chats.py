"""A task that wakes in a chat that rests, or that a restart ended, counts as an open chat.

A client sees it, can stop it, and can delete the chat, as if a person had written (BB-708).
"""

from __future__ import annotations

import threading

import pytest

from hachi.core.config import get_hachi_paths
from tests.integration.gateway_restarts import Gateway, World
from tests.integration.test_woken_tasks import (
    hold_the_model,
    read_file,
    read_run,
    serve,
    wait_for,
    wait_for_status,
    wake,
)

_PLACES = 3


@pytest.fixture(autouse=True)
def few_places(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the gateway have only a few chats open."""
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", str(_PLACES))


def _suspend(gateway: Gateway, chat: str) -> str:
    """Let the model suspend a task in a chat, and return the run's id."""
    before = {run["run_id"] for run in gateway.http.get("/runs").json()["runs"]}
    gateway.call_tool(chat, "core_suspend_workflow", reason="Clara has to approve the order")
    runs = gateway.http.get("/runs").json()["runs"]
    [run_id] = [str(run["run_id"]) for run in runs if run["run_id"] not in before]
    return run_id


def _open_resting_task(gateway: Gateway) -> tuple[str, str]:
    """Return a chat that rests, and the run of the task that waits in it."""
    chat = gateway.open_session()
    run_id = _suspend(gateway, chat)
    gateway.open_chats(_PLACES)
    assert chat not in gateway.runtime._agents
    return chat, run_id


def _open_ids(gateway: Gateway) -> set[str]:
    """Return the open chats, which are the same for the gateway and for its runtime."""
    assert set(gateway.runtime._agents) == set(gateway.plane._connections)
    return set(gateway.runtime._agents)


def test_a_client_follows_a_task_that_wakes_in_a_resting_chat(world: World) -> None:
    with serve(world) as gateway:
        chat, run_id = _open_resting_task(gateway)
        release = hold_the_model(world, gateway, run_id)

        assert chat in _open_ids(gateway)
        during = [event["event_type"] for event in gateway.events(chat)]
        release.set()
        wait_for_status(gateway, run_id, "completed")

    assert "session.chat.started" in during


def test_a_client_stops_a_task_that_wakes_in_a_resting_chat(world: World) -> None:
    with serve(world) as gateway:
        chat, run_id = _open_resting_task(gateway)
        hold_the_model(world, gateway, run_id)

        stopped = gateway.http.post(f"/sessions/{chat}/interrupt").json()

        assert stopped["interrupted"] is True
        ended = wait_for_status(gateway, run_id, "waiting")
    assert ended["detail"] == "The task was stopped before it was finished."


def test_a_chat_that_is_deleted_while_its_woken_task_runs_leaves_nothing(world: World) -> None:
    with serve(world) as gateway:
        chat, run_id = _open_resting_task(gateway)
        release = hold_the_model(world, gateway, run_id)
        saved_id = read_run(gateway, run_id)["session_id"]
        worker = gateway.runtime._agents[chat]._resident_worker
        assert worker is not None

        gateway.http.delete(f"/sessions/{saved_id}").raise_for_status()
        assert chat not in _open_ids(gateway)
        release.set()
        wait_for(lambda: not worker.is_running, "the woken task ends")

    for folder in {get_hachi_paths().data_dir, get_hachi_paths().state_dir}:
        left = [file.name for file in folder.rglob("*") if b"Clara" in read_file(file)]
        assert left == []


def test_chats_whose_tasks_woke_after_a_restart_rest_like_the_others(world: World) -> None:
    with serve(world) as gateway:
        runs = [_suspend(gateway, gateway.open_session()) for _ in range(2 * _PLACES)]
    with serve(world) as gateway:
        for run_id in runs:
            wake(gateway, run_id)
            wait_for_status(gateway, run_id, "completed")

        assert len(_open_ids(gateway)) == _PLACES


def test_a_task_that_wakes_while_every_chat_answers_starts_a_little_later(world: World) -> None:
    with serve(world) as gateway:
        _chat, run_id = _open_resting_task(gateway)
        asked = len(world.model.requests)
        world.model.hold = threading.Event()
        busy = [
            threading.Thread(target=gateway.say, args=(chat, "a long one"))
            for chat in _open_ids(gateway)
        ]
        for thread in busy:
            thread.start()
        wait_for(lambda: len(world.model.requests) == asked + _PLACES, "every chat answers")

        wake(gateway, run_id)
        threading.Event().wait(0.5)
        assert len(world.model.requests) == asked + _PLACES
        world.model.hold.set()

        wait_for_status(gateway, run_id, "completed")
        for thread in busy:
            thread.join()
        assert len(_open_ids(gateway)) == _PLACES
