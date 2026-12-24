"""A task that waits for a time goes on by itself when the time has come (BB-685)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta

import pytest

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime, set_active_runtime
from hachi.cli.gateway_server import _start_gateway_server
from hachi.core.runtime.state import RunStatus
from hachi.core.runtime.store import RunStateStore
from tests.integration.gateway_restarts import TOKEN, Gateway, World, run_gateway

_WAIT_SECONDS = 20.0


@pytest.fixture
def gateway(world: World) -> Iterator[Gateway]:
    with run_gateway() as running:
        set_active_runtime(running.runtime)
        yield running
        set_active_runtime(None)


def test_a_task_that_waits_for_a_time_goes_on_then(world: World, gateway: Gateway) -> None:
    session = gateway.open_session()
    at = _suspend_for(gateway, session, seconds=1.5)
    assert _status() == RunStatus.WAITING

    _wait_until_done()

    assert datetime.now().astimezone() >= at
    assert at.isoformat() in world.model.user_texts()[-1]


def test_it_goes_on_after_a_restart_when_no_chat_is_open(world: World) -> None:
    with run_gateway() as gateway:
        _suspend_for(gateway, gateway.open_session(), seconds=1.5)

    with _start_hachi():
        _wait_until_done()

    assert len(world.model.requests) == 2


def test_a_task_that_was_woken_before_its_time_does_not_go_on_twice(
    world: World, gateway: Gateway
) -> None:
    _suspend_for(gateway, gateway.open_session(), seconds=2)
    [run] = gateway.http.get("/runs").json()["runs"]
    gateway.http.post(f"/runs/{run['run_id']}/wake").raise_for_status()
    _wait_until_done()

    threading.Event().wait(2.5)

    assert len(world.model.requests) == 2


def test_the_model_learns_that_a_time_is_unusable(world: World, gateway: Gateway) -> None:
    session = gateway.open_session()

    reply = gateway.call_tool(
        session, "core_suspend_workflow", reason="Later", wait_kind="time", wait_key="tomorrow"
    )

    assert "'tomorrow' is not an ISO-8601 time" in reply
    assert gateway.http.get("/runs").json() == {"runs": []}


def _suspend_for(gateway: Gateway, session: str, seconds: float) -> datetime:
    """Let the model suspend a task until a time, and return the time."""
    at = datetime.now().astimezone() + timedelta(seconds=seconds)
    wait = {"wait_kind": "time", "wait_key": at.isoformat()}
    gateway.call_tool(session, "core_suspend_workflow", reason="Remind me", **wait)
    return at


@contextmanager
def _start_hachi() -> Iterator[_InProcessGatewayRuntime]:
    """Start the gateway as `hachi gateway` does, without opening a chat."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HACHI_GATEWAY_API_TOKEN", TOKEN)
        server, _url, runtime = _start_gateway_server(attach_runtime=True)
    assert runtime is not None
    try:
        yield runtime
    finally:
        runtime.shutdown()
        server.stop()
        set_active_runtime(None)


def _status() -> RunStatus:
    with closing(RunStateStore()) as store:
        [run] = store.list_all()
        return run.status


def _wait_until_done() -> None:
    clock = threading.Event()
    for _ in range(int(_WAIT_SECONDS / 0.05)):
        if _status() == RunStatus.COMPLETED:
            return
        clock.wait(0.05)
    raise AssertionError(f"the task is still {_status()}")
