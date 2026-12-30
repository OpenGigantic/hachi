"""Tests for the session event stream."""

from __future__ import annotations

import asyncio
import re
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import aclosing
from itertools import pairwise
from typing import Any, cast

import pytest
from fastapi import Request

from hachi.core.security import PermissionRequest, get_approval_registry
from hachi.gateway._running_turns import RunningTurns
from hachi.gateway.control_plane import GatewayControlPlane, GatewayProtocolError
from hachi.gateway.session_stream import StreamWindow, session_event_stream


class _Plane:
    """Replays a script of event batches; an exception in the script is raised instead."""

    def __init__(self, script: list[Any]) -> None:
        self.running_turns = RunningTurns()
        self._script = script
        self.calls: list[Any] = []

    def read_session_events(self, session_id: str, after: int, limit: int) -> dict[str, Any]:
        self.calls.append(("read", after))
        step = self._script.pop(0) if self._script else []
        if isinstance(step, Exception):
            raise step
        return {"events": step}

    def interrupt(self, session_id: str) -> dict[str, Any]:
        self.calls.append(("interrupt", session_id))
        return {}


class _Request:
    def __init__(self, disconnected: bool) -> None:
        self._disconnected = disconnected

    async def is_disconnected(self) -> bool:
        return self._disconnected


def _stream(
    plane: _Plane, *, disconnected: bool = False, after: int = 0, idle: int = 1
) -> list[str]:
    window = StreamWindow(after=after, poll_interval=0.0, max_idle_cycles=idle)

    async def collect() -> list[str]:
        stream = session_event_stream(
            cast(GatewayControlPlane, plane),
            cast(Request, _Request(disconnected)),
            "sess-1",
            window,
        )
        return [chunk async for chunk in stream]

    return asyncio.run(collect())


def _event(sequence: int) -> dict[str, Any]:
    return {"sequence": sequence, "event_type": "text.stream.delta", "payload": {}}


def test_events_that_are_there_together_are_one_chunk_and_the_cursor_follows_them() -> None:
    """BB-1480: WebKit 26 shows only the first of several chunks that arrive together."""
    plane = _Plane([[_event(3), _event(4)], [_event(6)]])

    chunks = _stream(plane, after=2)

    assert chunks[0] == ": connected\n\n"
    assert [re.findall("^id: .*$", c, re.MULTILINE) for c in chunks[1:3]] == [
        ["id: 3", "id: 4"],
        ["id: 6"],
    ]
    assert all(c.endswith("\n\n") for c in chunks)
    assert [call for call in plane.calls if call[0] == "read"][:3] == [
        ("read", 2),
        ("read", 4),
        ("read", 6),
    ]


def test_no_chunk_follows_right_after_another() -> None:
    """BB-1480: chunks that are sent at the same moment also arrive together."""
    plane = _Plane([[_event(1)], [_event(2)], [], [_event(3)], [], GatewayProtocolError("closed")])
    window = StreamWindow(after=0, poll_interval=0.0, max_idle_cycles=9)

    async def read_times() -> list[float]:
        stream = session_event_stream(
            cast(GatewayControlPlane, plane), cast(Request, _Request(False)), "sess-1", window
        )
        return [asyncio.get_running_loop().time() async for _chunk in stream]

    times = asyncio.run(read_times())

    assert len(times) == 7
    assert min(later - earlier for earlier, later in pairwise(times)) > 0.02


def test_a_comment_follows_the_last_events_of_a_turn_that_goes_quiet() -> None:
    """BB-1518: WebKit on Linux can hold back the last chunk until another one arrives."""
    plane = _Plane([[_event(1)], [_event(2)], [], [], [], GatewayProtocolError("closed")])

    with plane.running_turns.answer({"sess-1"}, None):
        chunks = _stream(plane)

    assert [chunk.split("\n")[0] for chunk in chunks] == [
        ": connected",
        "id: 1",
        "id: 2",
        ": keepalive",
        "event: closed",
    ]


def test_an_idle_session_gets_keepalives_until_the_idle_limit() -> None:
    chunks = _stream(_Plane([]), idle=3)

    assert chunks == [": connected\n\n", ": keepalive\n\n", ": keepalive\n\n"]


def test_a_session_closed_mid_stream_ends_with_a_closed_event() -> None:
    chunks = _stream(_Plane([[_event(1)], GatewayProtocolError("closed")]))

    assert chunks[-1] == "event: closed\ndata: {}\n\n"


def test_a_disconnected_client_interrupts_the_turn_without_reading() -> None:
    plane = _Plane([[_event(1)]])

    chunks = _stream(plane, disconnected=True)

    assert chunks == [": connected\n\n"]
    assert plane.calls == [("interrupt", "sess-1")]


@pytest.fixture
def waiting_approval() -> Iterator[None]:
    """Park an approval request for the session under test."""
    request = PermissionRequest(
        request_id="stream-approval",
        operation="execute",
        tool="run_terminal_command",
        target="touch note",
        reason="not allowed",
        policy_summary="guided",
        session_id="sess-1",
    )
    get_approval_registry().create(request)
    yield
    get_approval_registry().wait(request.request_id, timeout=0)


@pytest.mark.usefixtures("waiting_approval")
def test_leaving_the_chat_keeps_a_turn_that_waits_for_an_approval() -> None:
    """BB-1405: the person may have left to answer on the approvals screen."""
    plane = _Plane([[_event(1)]])

    _stream(plane, disconnected=True)

    assert plane.calls == []


@pytest.mark.usefixtures("waiting_approval")
def test_the_stream_stays_open_while_an_approval_waits() -> None:
    """BB-1405: the reply comes after the answer, which can take longer than the idle limit."""
    plane = _Plane([[], [], [], [_event(7)], GatewayProtocolError("closed")])

    chunks = _stream(plane, idle=1)

    assert any(chunk.startswith("id: 7") for chunk in chunks)


class _Log(_Plane):
    """An event log that a test writes to while a stream reads it."""

    def __init__(self) -> None:
        super().__init__([])
        self.events: list[dict[str, Any]] = []
        self.after_read: Callable[[], None] = lambda: None

    def read_session_events(self, session_id: str, after: int, limit: int) -> dict[str, Any]:
        batch = {"events": self.events[after : after + limit]}
        self.calls.append(("read", after))
        self.after_read()
        return batch

    def record(self) -> None:
        """Record an event as an agent does: first in the log, then the bell."""
        self.events.append(_event(len(self.events) + 1))
        self.running_turns.note_event("sess-1")

    def wait_for_reads(self, count: int) -> None:
        """Wait until the stream has looked at the log this often."""
        deadline = time.monotonic() + 20
        while len(self.calls) < count:
            assert time.monotonic() < deadline, f"{len(self.calls)} of {count} reads"
            time.sleep(0.005)


def _follow(log: _Log, write: Callable[[], None], *, events: int, idle: int = 10) -> list[str]:
    """Read some events while a thread runs *write*. Waiting for a poll takes too long."""
    window = StreamWindow(after=0, poll_interval=60.0, max_idle_cycles=idle)

    async def read() -> list[str]:
        stream = session_event_stream(
            cast(GatewayControlPlane, log), cast(Request, _Request(False)), "sess-1", window
        )
        seen: list[str] = []
        async with asyncio.timeout(20), aclosing(cast(Any, stream)) as chunks:
            async for chunk in cast(AsyncIterator[str], chunks):
                # Events that come together share a chunk.
                seen += [event for event in chunk.split("\n\n") if event.startswith("id: ")]
                if len(seen) == events:
                    break
        return seen

    writer = threading.Thread(target=write)
    writer.start()
    try:
        return asyncio.run(read())
    finally:
        writer.join()


def test_no_event_waits_for_the_next_poll() -> None:
    """BB-1465: each one is recorded at another moment of the stream's round."""
    log = _Log()

    def write() -> None:
        for number in range(40):
            log.wait_for_reads(number + 1)
            time.sleep(number / 1000)
            log.record()

    with log.running_turns.answer({"sess-1"}, None):
        seen = _follow(log, write, events=40)

    assert len(seen) == 40


def test_an_event_that_just_missed_a_poll_wakes_the_stream() -> None:
    """BB-1465: the poll finds nothing, and the bell rings before the stream waits for it."""
    log = _Log()

    def record_once() -> None:
        log.after_read = lambda: None
        log.record()

    log.after_read = record_once

    with log.running_turns.answer({"sess-1"}, None):
        seen = _follow(log, lambda: None, events=1)

    assert len(seen) == 1


def test_events_of_another_session_do_not_wake_the_stream() -> None:
    log = _Log()

    def write() -> None:
        log.wait_for_reads(1)
        for _ in range(20):
            log.running_turns.note_event("sess-2")
            time.sleep(0.01)
        log.record()

    with log.running_turns.answer({"sess-1"}, None):
        _follow(log, write, events=1)

    assert log.calls == [("read", 0), ("read", 0)]


def test_a_wake_up_without_news_uses_up_no_idle_time() -> None:
    """An agent that replaces the session's agent records events while it starts."""
    log = _Log()

    def write() -> None:
        for _ in range(5):
            log.wait_for_reads(len(log.calls) + 1)
            time.sleep(0.05)
            log.running_turns.note_event("sess-1")
        log.record()

    assert len(_follow(log, write, events=1, idle=2)) == 1


def test_a_stream_that_ended_is_not_woken_any_more() -> None:
    log = _Log()
    log.events.append(_event(1))
    calls: list[object] = []

    class _Loop(asyncio.SelectorEventLoop):
        def call_soon_threadsafe(self, *args: Any, **kwargs: Any) -> asyncio.Handle:
            calls.append(args)
            return super().call_soon_threadsafe(*args, **kwargs)

    async def read_and_leave() -> int:
        window = StreamWindow(after=0, poll_interval=10.0, max_idle_cycles=1)
        stream = session_event_stream(
            cast(GatewayControlPlane, log), cast(Request, _Request(False)), "sess-1", window
        )
        assert len([chunk async for chunk in stream]) == 2
        before = len(calls)
        log.record()
        return len(calls) - before

    with asyncio.Runner(loop_factory=_Loop) as runner:
        assert runner.run(read_and_leave()) == 0
