"""BB-431: a client knows which turn each event belongs to, and gets it at once.

Events didn't name their turn, so a client that applied what followed its cursor to the
message on the screen could show the answer of the turn before.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import httpx
import pytest

from hachi.core.llm import today_utc_str
from hachi.core.sessions import SessionStore
from tests.integration.gateway_restarts import (
    Gateway,
    World,
    first_run,
    run_gateway,
)

STARTED, COMPLETED = "session.chat.started", "session.chat.completed"
FAILED = "session.chat.failed"


@contextmanager
def _read_stream(gateway: Gateway, session_id: str, **query: float) -> Iterator[Iterator[Any]]:
    """Open a stream as a client of its own, and yield its events with their time of arrival."""
    http = httpx.Client(base_url=gateway.http.base_url, headers=gateway.http.headers, timeout=20)
    url = f"/sessions/{session_id}/stream"

    def _events(lines: Iterator[str]) -> Iterator[tuple[float, dict[str, Any]]]:
        for line in lines:
            if line.startswith("data: ") and line != "data: {}":
                yield time.monotonic(), json.loads(line.removeprefix("data: "))

    with http, http.stream("GET", url, params=query) as response:
        yield _events(response.iter_lines())


def _of_turns(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Leave out what happened before the first turn, while the session started."""
    first = next(i for i, event in enumerate(events) if event["event_type"] == STARTED)
    return events[first:]


def test_every_event_of_a_turn_names_it(world: World) -> None:
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        turns = [gateway.post(session_id, text).json()["turn_id"] for text in ("one", "two")]
        events = _of_turns(gateway.events(session_id))

    assert len(set(turns)) == 2
    for turn, text in zip(turns, ("one", "two"), strict=True):
        own = [event for event in events if event["turn_id"] == turn]
        assert own[0]["event_type"] == STARTED
        assert own[0]["payload"]["user_input"] == text
        assert own[-1]["event_type"] == COMPLETED
        said = [e["payload"]["text"] for e in own if e["event_type"] == "text.stream.delta"]
        assert "".join(said) == f"RESULT {text}"


def test_a_client_finds_its_own_turn_by_the_key_it_sent(world: World) -> None:
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        path, key = f"/sessions/{session_id}/messages", {"Idempotency-Key": "from-this-tab"}
        sent = gateway.http.post(path, json={"prompt": "mine"}, headers=key).json()
        gateway.say(session_id, "from another client")
        started = [e for e in gateway.events(session_id) if e["event_type"] == STARTED]

    assert [event["payload"]["request_id"] for event in started] == ["from-this-tab", None]
    assert started[0]["turn_id"] == sent["turn_id"]


@pytest.mark.parametrize("which", ["gateway", "saved"])
def test_saved_history_names_the_turns_too(world: World, which: str) -> None:
    session_id = getattr(first_run("one"), which)

    with run_gateway() as gateway:
        before = gateway.events(session_id)
        turn = gateway.post(session_id, "two").json()["turn_id"]
        after = gateway.events(session_id, after=before[-1]["sequence"])

    assert len({event["turn_id"] for event in before}) == 1
    assert before[0]["turn_id"] not in (None, turn)
    assert {event["turn_id"] for event in after} == {turn}


def test_the_stream_brings_a_turn_the_moment_it_happens(world: World) -> None:
    """It used to look for events once in *poll_interval* while the session was idle."""
    late = []
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        with _read_stream(gateway, session_id, poll_interval=5) as events:
            for _ in range(3):
                time.sleep(0.3)  # The stream has caught up, and waits.
                gateway.say(session_id, "hello")
                answered = time.monotonic()
                arrived = next(at for at, event in events if event["event_type"] == COMPLETED)
                late.append(arrived - answered)

    assert max(late) < 0.5, late


def _hold_turn(world: World, gateway: Gateway, session_id: str) -> threading.Thread:
    """Send a message, and return its sender once the model has it and says nothing."""
    world.model.requests.clear()
    world.model.hold = threading.Event()
    sender = threading.Thread(target=gateway.say, args=(session_id, "think"))
    sender.start()
    while not world.model.requests:
        time.sleep(0.02)
    return sender


def test_the_end_of_a_quiet_turn_reaches_every_stream_at_once(world: World) -> None:
    """BB-1465: a quiet stream slept through what the model wrote, for *poll_interval*."""
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        with _read_stream(gateway, session_id, poll_interval=10) as early:
            sender = _hold_turn(world, gateway, session_id)
            with _read_stream(gateway, session_id, poll_interval=10) as later:
                assert next(e for _at, e in later if e["event_type"] == STARTED)
                time.sleep(0.5)  # Both have caught up, and wait.
                assert world.model.hold is not None
                world.model.hold.set()
                released = time.monotonic()
                late = [
                    next(at for at, event in events if event["event_type"] == COMPLETED) - released
                    for events in (early, later)
                ]
            sender.join()

    assert max(late) < 5, late


def test_a_stream_under_the_saved_id_gets_a_resumed_turn_at_once(world: World) -> None:
    """BB-1465: the events of a resumed chat are recorded under its other id."""
    ids = first_run("one")
    with run_gateway() as gateway:
        after = gateway.events(ids.saved)[-1]["sequence"]
        with _read_stream(gateway, ids.saved, poll_interval=10, after=after) as events:
            sent = time.monotonic()
            gateway.say(ids.gateway, "two")
            arrived = next(at for at, event in events if event["event_type"] == COMPLETED)

    assert arrived - sent < 5


def test_the_stream_stays_open_while_a_turn_is_quiet(world: World) -> None:
    """A model can think for longer than the idle limit."""
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        world.model.hold = threading.Event()
        with _read_stream(gateway, session_id, poll_interval=0.1, max_idle_cycles=3) as events:
            sender = threading.Thread(target=gateway.say, args=(session_id, "think"))
            sender.start()
            threading.Timer(1.5, world.model.hold.set).start()
            seen = [event["event_type"] for _at, event in events]  # Until the stream ends.
            sender.join()

    assert COMPLETED in seen


def test_a_turn_goes_on_when_its_reader_leaves(world: World) -> None:
    """A person reloads the page, or looks into another chat, while Hachi works."""
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        world.model.hold = threading.Event()
        replies: list[str] = []
        sender = threading.Thread(target=lambda: replies.append(gateway.say(session_id, "work")))
        with _read_stream(gateway, session_id) as events:
            sender.start()
            started = next(event for _at, event in events if event["event_type"] == STARTED)
        time.sleep(1.5)  # The gateway notices that the reader has left.
        running = _of_turns(gateway.events(session_id))
        world.model.hold.set()
        sender.join()
        with _read_stream(gateway, session_id, after=running[-1]["sequence"]) as events:
            rest = [next(events)[1] for _ in range(3)]

    assert replies == ["RESULT work"]
    assert running[0]["payload"]["user_input"] == "work"
    assert {event["turn_id"] for event in [*running, *rest]} == {started["turn_id"]}


def test_a_retry_while_the_first_request_still_runs_gets_its_answer(world: World) -> None:
    """BB-432: a client whose connection dropped sends the message again."""
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        world.model.hold = threading.Event()
        path, key = f"/sessions/{session_id}/messages", {"Idempotency-Key": "one-message"}

        def _send() -> dict[str, Any]:
            return dict(gateway.http.post(path, json={"prompt": "work"}, headers=key).json())

        with ThreadPoolExecutor() as clients:
            first, retry = clients.submit(_send), clients.submit(_send)
            time.sleep(0.5)
            world.model.hold.set()
            answers = first.result(), retry.result()

    assert answers[0] == answers[1]
    assert len(world.model.requests) == 1


def test_a_turn_that_fails_says_so(world: World) -> None:
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        world.model.fails = True
        failed = gateway.post(session_id, "one")
        world.model.fails = False
        gateway.say(session_id, "two")
        events = _of_turns(gateway.events(session_id))

    assert failed.status_code == 400
    ends = [event for event in events if event["event_type"] in (COMPLETED, FAILED)]
    assert [event["event_type"] for event in ends] == [FAILED, COMPLETED]
    assert ends[0]["turn_id"] == events[0]["turn_id"] != ends[1]["turn_id"]
    assert ends[0]["payload"]["error"]


def test_every_reader_of_a_failed_turn_gets_the_reason_that_its_sender_gets(world: World) -> None:
    """BB-463: another tab showed the address of the provider and a link for developers."""
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        world.model.fails = True
        answer = gateway.post(session_id, "one").json()
        last = gateway.events(session_id)[-1]

    assert last["event_type"] == FAILED
    assert last["payload"]["error"] == answer["message"]


@pytest.mark.parametrize("which", ["gateway", "saved"])
def test_a_turn_that_failed_is_still_there_until_another_one_is_saved(
    world: World, which: str
) -> None:
    """BB-463: a reload hid the question and the reason, so there was nothing to try again."""
    ids = first_run("one")
    with run_gateway() as gateway:
        world.model.fails = True
        message = {"prompt": "two", "idempotency_key": "k2"}
        gateway.http.post(f"/sessions/{ids.gateway}/messages", json=message)
        failed = gateway.events(getattr(ids, which))
        world.model.fails = False
        gateway.say(ids.gateway, "three")
        saved = gateway.events(getattr(ids, which))

    started, ended = [e for e in failed if e["event_type"] in (STARTED, FAILED)]
    assert (started["event_type"], ended["event_type"]) == (STARTED, FAILED)
    assert started["payload"]["user_input"] == "two"
    assert started["payload"]["request_id"] == "k2"
    assert failed[0]["turn_id"] != started["turn_id"] == ended["turn_id"]
    assert FAILED not in [event["event_type"] for event in saved]


def test_a_turn_that_a_cap_refuses_ends_like_any_other(world: World) -> None:
    world.set_limits("max_daily_cost_usd = 1.0")
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        SessionStore().record_daily_cost(today_utc_str(), 2.0)
        refused = gateway.post(session_id, "one").json()
        last = gateway.events(session_id)[-1]

    assert "aily cost cap" in refused["notice"]
    assert (last["event_type"], last["turn_id"]) == (COMPLETED, refused["turn_id"])
    assert last["payload"]["notice"] == refused["notice"]


@pytest.mark.parametrize("which", ["gateway", "saved"])
def test_a_long_answer_can_be_read_from_its_start_while_it_runs(world: World, which: str) -> None:
    """BB-465: a page that is reloaded needs the question and all the text so far."""
    words = tuple(f"w{number} " for number in range(2_500))
    ids = first_run("one")
    with run_gateway() as gateway:
        gateway.say(ids.gateway, "two")
        world.model.preamble, world.model.hold = words, threading.Event()
        sender = threading.Thread(target=gateway.say, args=(ids.gateway, "write a lot"))
        with _read_stream(gateway, ids.gateway) as live:
            sender.start()
            next(event for _at, event in live if event["payload"].get("text") == words[-1])
        events: list[dict[str, Any]] = []
        while page := gateway.events(
            getattr(ids, which), after=events[-1]["sequence"] if events else 0
        ):
            events += page
        world.model.hold.set()
        sender.join()

    turns = list(dict.fromkeys(event["turn_id"] for event in events if event["turn_id"]))
    running = [event for event in events if event["turn_id"] == turns[-1]]
    assert len(turns) == 3
    assert running[0]["payload"]["user_input"] == "write a lot"
    said = [e["payload"]["text"] for e in running if e["event_type"] == "text.stream.delta"]
    assert "".join(said) == "".join(words)
