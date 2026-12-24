"""BB-581 and BB-582: what clients get from a gateway that is stopping.

The gateway still answers while it ends its sessions. The model sends the first part of an
answer and then waits, so each test decides what arrives in the meantime.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import httpx
import pytest

from tests.integration.gateway_restarts import (
    CONNECT,
    Gateway,
    World,
    first_run,
    run_gateway,
    sql,
)

FIRST_PART = "The first part."


@pytest.fixture
def held(world: World) -> Iterator[World]:
    """A world whose model sends the first part of an answer, and holds back the rest."""
    world.model.preamble = (FIRST_PART,)
    world.model.hold = threading.Event()
    yield world
    world.model.hold.set()


def _wait_until(is_true: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 20
    while not is_true():
        assert time.monotonic() < deadline, what
        time.sleep(0.02)


def _ask(clients: ThreadPoolExecutor, gateway: Gateway, session_id: str) -> Future[httpx.Response]:
    turn = clients.submit(gateway.post, session_id, "a question")
    _wait_until(
        lambda: any(e["event_type"] == "text.stream.delta" for e in gateway.events(session_id)),
        "the answer never started",
    )
    return turn


@contextmanager
def _stopping(gateway: Gateway, clients: ThreadPoolExecutor) -> Iterator[str]:
    """Stop the gateway, and run the block with a session that hasn't quite ended yet.

    The program that runs the gateway is still busy with the session's last event.
    """
    has_begun, may_end = threading.Event(), threading.Event()

    def _listen(name: str, _payload: dict[str, Any]) -> None:
        if name == "session.shutdown":
            has_begun.set()
            assert may_end.wait(timeout=20)

    gateway.runtime._on_event = _listen
    session_id = gateway.open_session()
    ending = clients.submit(gateway.runtime.shutdown)
    try:
        assert has_begun.wait(timeout=20)
        yield session_id
    finally:
        may_end.set()
        ending.result(timeout=20)


def _assert_refused(response: httpx.Response) -> None:
    assert response.status_code == 503, response.text
    error = response.json().get("error") or response.json()
    assert error["code"] == "service_unavailable"
    assert "stopping" in error["message"]


def _open(gateway: Gateway, _session_id: str) -> httpx.Response:
    return gateway.http.post("/sessions", json=CONNECT)


def _say(gateway: Gateway, session_id: str) -> httpx.Response:
    return gateway.post(session_id, "a late question")


def _complete(gateway: Gateway, _session_id: str) -> httpx.Response:
    body = {"messages": [{"role": "user", "content": "a late question"}]}
    return gateway.http.post("/v1/chat/completions", json=body)


def _deliver(gateway: Gateway, _session_id: str) -> httpx.Response:
    message = {"sender_id": "someone", "text": "a late question"}
    return gateway.http.post("/channels/web-form/inbound", json=message)


@pytest.mark.parametrize("send", [_open, _say, _complete, _deliver])
def test_a_stopping_gateway_takes_nothing_new(
    world: World, send: Callable[[Gateway, str], httpx.Response]
) -> None:
    """BB-582: a new session got an agent, and its message a paid answer."""
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        with _stopping(gateway, clients) as session_id:
            _assert_refused(send(gateway, session_id))
    assert world.model.requests == []
    assert sql("SELECT count(*) FROM sessions") == [(1,)]


def test_a_stopping_gateway_resumes_no_saved_session(world: World) -> None:
    saved = first_run("first")
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        with _stopping(gateway, clients):
            _assert_refused(gateway.post(saved.gateway, "second"))
    assert len(world.model.requests) == 1


def test_a_session_that_starts_during_the_stop_is_refused(world: World) -> None:
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        gateway.runtime.hold_boot = threading.Event()
        opening = clients.submit(gateway.http.post, "/sessions", json=CONNECT)
        assert gateway.runtime.boot_started.wait(timeout=20)
        gateway.runtime.shutdown()
        gateway.runtime.hold_boot.set()

        _assert_refused(opening.result(timeout=20))
        assert gateway.runtime._agents == {}


def test_a_message_that_waits_is_saved_as_stopped(held: World) -> None:
    """BB-582: it got a 400 with "Unknown session_id", and was lost."""
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        session_id = gateway.open_session()
        turn = _ask(clients, gateway, session_id)
        waiting = [clients.submit(gateway.post, session_id, f"later {n}") for n in range(2)]
        _wait_until(lambda: gateway.plane.running_turns._running[session_id] == 3, "nobody waits")

        gateway.runtime.shutdown()

        answers = [each.result(timeout=20) for each in (turn, *waiting)]
    assert [answer.status_code for answer in answers] == [200, 200, 200]
    assert {answer.json()["outcome"] for answer in answers} == {"cancelled"}
    asked = {text for (text,) in sql("SELECT content FROM messages WHERE role = 'user'")}
    assert asked == {"a question", "later 0", "later 1"}
    assert len(held.model.requests) == 1


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "streamed"])
def test_an_openai_client_learns_that_its_request_was_stopped(held: World, stream: bool) -> None:
    """BB-581: it got a 400 that blamed the request, with "Unknown session_id"."""
    body = {"messages": [{"role": "user", "content": "a question"}], "stream": stream}
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        request = clients.submit(gateway.http.post, "/v1/chat/completions", json=body)
        _wait_until(lambda: bool(_first_parts(gateway)), "the answer never started")

        gateway.runtime.shutdown()

        response = request.result(timeout=20)
    if stream:
        error = _last_event(response)["error"]
    else:
        assert response.status_code == 503
        assert response.headers["x-should-retry"] == "false"
        error = response.json()["error"]
    assert error["code"] == "cancelled"
    assert sql("SELECT count(*) FROM sessions") == [(0,)]
    [(spent_today,)] = sql("SELECT total_cost_usd FROM daily_spend")
    assert spent_today > 0


def _first_parts(gateway: Gateway) -> list[Any]:
    with gateway.runtime._agents_lock:
        agents = [request.agent for request in gateway.runtime._requests.values()]
    events = [event for agent in agents for event in agent.snapshot_runtime_events(limit=100)]
    return [event for event in events if event.name == "text.stream.delta"]


def _last_event(response: httpx.Response) -> dict[str, Any]:
    last = response.text.strip().split("\n\n")[-1]
    return dict(json.loads(last.removeprefix("data: ")))
