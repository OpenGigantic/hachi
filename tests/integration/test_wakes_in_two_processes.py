"""Of several Hachi on one home, the one that has the chat open carries on its task (BB-684)."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from hachi.cli.gateway_runtime import set_active_runtime
from hachi.core.config import get_hachi_paths
from hachi.core.sessions import SessionStore
from hachi.jobs import Job, JobRegistry, JobWorker, SQLiteJobQueue
from tests.integration.gateway_restarts import Gateway, World, run_gateway

_WAIT_SECONDS = 20.0
_SOME_POLLS = 1.5  # A worker looks for a job every half second.
_OPEN_A_CHAT = """
import sys
from hachi.core.sessions import SessionStore
store = SessionStore()
store.links.hold(sys.argv[1], int(sys.argv[2]))
print("open", flush=True)
sys.stdin.read()
"""
_LOOK = """
import sys
from hachi.core.sessions import SessionStore
print(SessionStore().links.is_open_elsewhere(sys.argv[1]))
"""


@pytest.fixture
def gateway(world: World) -> Iterator[Gateway]:
    with run_gateway() as running:
        yield running
        set_active_runtime(None)


def test_a_hachi_that_can_not_carry_on_tasks_leaves_them(gateway: Gateway) -> None:
    """`hachi run --repl` used up the attempts of the job, and the task was never done."""
    run = _suspend(gateway, gateway.open_session())
    gateway.http.post(f"/runs/{run}/wake").raise_for_status()
    threading.Event().wait(_SOME_POLLS)
    assert _job() == ("pending", 0)

    set_active_runtime(gateway.runtime)

    _wait_until_done(gateway, run)


def test_the_hachi_that_has_the_chat_open_carries_on_its_task(gateway: Gateway) -> None:
    set_active_runtime(gateway.runtime)
    session = gateway.open_session()
    run = _suspend(gateway, session)
    with _open_in_another_process(_saved_id(gateway, session), run=2):
        gateway.http.post(f"/runs/{run}/wake").raise_for_status()
        threading.Event().wait(_SOME_POLLS)
        assert _job() == ("pending", 0)

    _wait_until_done(gateway, run)  # The other process is gone, and nothing is lost.


def test_a_chat_that_can_not_carry_on_its_task_does_not_hold_it_up(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """A chat of `hachi channel` can stay open for months, and it takes no wakes."""
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "1")
    gateway: Gateway = request.getfixturevalue("gateway")
    set_active_runtime(gateway.runtime)
    session = gateway.open_session()
    run, saved = _suspend(gateway, session), _saved_id(gateway, session)
    gateway.open_session()  # So the first chat rests.
    assert session not in gateway.runtime._agents
    with _open_in_another_process(saved, run=0):
        gateway.http.post(f"/runs/{run}/wake").raise_for_status()

        _wait_until_done(gateway, run)


def test_a_chat_is_open_until_its_last_agent_ends(gateway: Gateway) -> None:
    session = gateway.open_session()
    saved = _saved_id(gateway, session)
    assert _looks_open_to_another_process(saved)

    gateway.runtime.update_permissions({"tier": "guided"})
    assert _looks_open_to_another_process(saved)
    store = SessionStore()
    assert not store.links.is_open_elsewhere(saved)
    store.shutdown()

    gateway.http.delete(f"/sessions/{session}").raise_for_status()
    assert not _looks_open_to_another_process(saved)


def test_a_job_that_another_process_has_to_run_does_not_hold_up_the_others(
    tmp_path: Path,
) -> None:
    done: list[str] = []
    registry = JobRegistry()
    registry.register("theirs", lambda: done.append("theirs"), may_run=lambda job: False)
    registry.register("ours", lambda: done.append("ours"))
    queue = SQLiteJobQueue(tmp_path / "jobs.db")
    for name in ("theirs", "ours"):
        queue.enqueue(Job(job_id=name, name=name, handler_name=name))
    worker = JobWorker(queue, registry=registry)

    assert [worker.execute_one(), worker.execute_one()] == [True, False]

    assert done == ["ours"]
    queue.shutdown()


def _suspend(gateway: Gateway, session: str) -> str:
    """Let the model suspend a task, and return the run's id."""
    gateway.call_tool(session, "core_suspend_workflow", reason="Clara has to approve the order")
    [run] = gateway.http.get("/runs").json()["runs"]
    return str(run["run_id"])


def _saved_id(gateway: Gateway, session: str) -> str:
    return str(gateway.runtime._agents[session]._session_id)


@contextmanager
def _open_in_another_process(saved_id: str, run: int) -> Iterator[None]:
    """Hold a chat open in another process, which is killed at the end."""
    command = [sys.executable, "-c", _OPEN_A_CHAT, saved_id, str(run)]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as other:
        assert other.stdout is not None
        assert other.stdout.readline() == "open\n"
        yield
        other.kill()


def _looks_open_to_another_process(saved_id: str) -> bool:
    command = [sys.executable, "-c", _LOOK, saved_id]
    answer = subprocess.run(command, capture_output=True, text=True, check=True).stdout
    return {"True": True, "False": False}[answer.strip()]


def _job() -> tuple[str, int]:
    """Return the status of the job that carries on the task, and its attempts so far."""
    with closing(sqlite3.connect(get_hachi_paths().state_dir / "jobs.db")) as conn:
        query = "SELECT status, attempt FROM jobs WHERE handler_name = 'resume_run'"
        [(status, attempt)] = conn.execute(query)
        return status, attempt


def _wait_until_done(gateway: Gateway, run: str) -> None:
    clock = threading.Event()
    for _ in range(int(_WAIT_SECONDS / 0.05)):
        if gateway.http.get(f"/runs/{run}").json()["status"] == "completed":
            return
        clock.wait(0.05)
    raise AssertionError("the task was never carried on")
