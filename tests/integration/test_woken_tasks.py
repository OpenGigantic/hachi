"""A task that somebody wakes runs in the worker of its own conversation (BB-680)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator

import pytest

from hachi.cli.gateway_runtime import set_active_runtime
from hachi.core.config import get_hachi_paths
from tests.integration.gateway_restarts import Gateway, World, run_gateway, sql

_WAIT_SECONDS = 20.0


@pytest.fixture
def gateway(world: World) -> Iterator[Gateway]:
    with run_gateway() as running:
        set_active_runtime(running.runtime)
        yield running
        if world.model.hold is not None:
            world.model.hold.set()
        set_active_runtime(None)


def _save_a_setting(gateway: Gateway, _session: str) -> None:
    gateway.runtime.update_permissions({"tier": "guided"})


def _close(gateway: Gateway, session: str) -> None:
    gateway.http.delete(f"/sessions/{session}").raise_for_status()


@pytest.mark.parametrize("end", [_save_a_setting, _close])
def test_an_agent_that_ends_during_a_woken_task_ends_completely(
    world: World,
    gateway: Gateway,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    end: Callable[[Gateway, str], None],
) -> None:
    caplog.set_level(logging.WARNING)
    session = gateway.open_session()
    run = suspend(gateway, session)
    last_step = threading.Event()
    monkeypatch.setattr(gateway.runtime._agents[session].mcp_manager, "shutdown", last_step.set)
    world.model.hold = threading.Event()
    wake(gateway, run)
    wait_for(lambda: len(world.model.requests) == 2, "the woken task asks the model")

    end(gateway, session)
    world.model.hold.set()

    assert last_step.wait(_WAIT_SECONDS)
    assert "Agent shutdown failed" not in caplog.text


def test_a_conversation_closed_during_a_woken_task_gets_its_end_and_digest(
    world: World, gateway: Gateway
) -> None:
    session = gateway.open_session()
    run = suspend(gateway, session)
    world.model.hold = threading.Event()
    wake(gateway, run)
    wait_for(lambda: len(world.model.requests) == 2, "the woken task asks the model")

    _close(gateway, session)
    world.model.hold.set()

    wait_for(lambda: sql("SELECT ended_at FROM sessions") != [(None,)], "the conversation ends")
    [digest] = get_hachi_paths().data_dir.rglob("journal/*.og")
    assert "core_suspend_workflow" in digest.read_text(encoding="utf-8")


def suspend(gateway: Gateway, session: str) -> str:
    """Let the model suspend a task, and return the run's id."""
    gateway.call_tool(session, "core_suspend_workflow", reason="Clara has to approve the order")
    [run] = gateway.http.get("/runs").json()["runs"]
    assert run["status"] == "waiting"
    return str(run["run_id"])


def wake(gateway: Gateway, run_id: str) -> None:
    body = {"result": {"decision": "approved"}}
    gateway.http.post(f"/runs/{run_id}/wake", json=body).raise_for_status()


def wait_for(happened: Callable[[], bool], what: str) -> None:
    clock = threading.Event()
    for _ in range(int(_WAIT_SECONDS / 0.05)):
        if happened():
            return
        clock.wait(0.05)
    raise AssertionError(f"this never happened: {what}")
