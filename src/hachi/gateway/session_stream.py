"""Stream a session's runtime events to the client as Server-Sent Events.

``GET /sessions/{session_id}/stream`` returns this stream after it checks ownership and
that the session's events can be read.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import anyio
from fastapi import Request

from hachi.core.security import get_approval_registry
from hachi.gateway.control_plane import (
    GatewayControlPlane,
    GatewayProtocolError,
    GatewayUnavailableError,
)

if TYPE_CHECKING:
    from hachi.gateway.session_view import SessionView

# How long a stream lets events gather after it woke up. Text arrives in small pieces, and a
# browser draws the whole message again for each batch. It is also the least time between two
# chunks: of those that arrive together, WebKit 26 can give the page only the first one until
# more data comes, which hid approval requests (BB-1480).
_BUSY_PAUSE_SECONDS = 0.033


@dataclass(frozen=True, slots=True)
class StreamWindow:
    """Where the stream starts and how it waits while the session is idle or quiet."""

    after: int
    poll_interval: float
    max_idle_cycles: int


def _handle_disconnect(control_plane: GatewayControlPlane, session_id: str | None) -> None:
    """Interrupt the session's turn, unless it waits for an approval.

    With uvicorn a turn goes on when its reader leaves, because Starlette cancels the stream
    before it gets here. A person can reload the page or open it twice.

    The person may have left the chat to answer the request on the approvals screen.
    The request still times out if nobody does.
    """
    if session_id is not None and not _waits_for_approval(session_id):
        control_plane.interrupt(session_id)


def _waits_for_approval(session_id: str | None) -> bool:
    """Return whether an approval request of the session waits for a person."""
    return session_id is not None and bool(get_approval_registry().pending_for(session_id))


@dataclass(frozen=True, slots=True)
class _Source:
    """Where the stream reads the session, which it finds anew each time if it has a view."""

    control_plane: GatewayControlPlane
    session_id: str
    view: SessionView | None

    def gateway_id(self) -> str:
        """Return the id that the session's events are recorded under."""
        return self.session_id if self.view is None else self.view.gateway_id()

    def live_session(self) -> str | None:
        """Return the id of the live session, or None if there is none for this caller."""
        return self.session_id if self.view is None else self.view.live_session()

    def poll(self, after: int) -> tuple[str | None, dict[str, Any]]:
        """Return the id of the live session and the next events after a cursor."""
        if self.view is not None:
            return self.view.live_session(), self.view.read_events(after, 100)
        batch = self.control_plane.read_session_events(
            session_id=self.session_id, after=after, limit=100
        )
        return self.session_id, batch


async def session_event_stream(
    control_plane: GatewayControlPlane,
    request: Request,
    session_id: str,
    window: StreamWindow,
    view: SessionView | None = None,
) -> AsyncIterator[str]:
    """Yield the session's events as they arrive, with keepalives while it is idle.

    The stream ends after ``window.max_idle_cycles`` idle polls, when the client
    disconnects, or when the session closes. A session that answers a message isn't idle,
    and neither is one whose approval request waits for a person.

    While there is nothing new, the stream waits for up to ``poll_interval``. The session's
    bell wakes it when an event is recorded, and then it pauses for a moment after each look
    at the log, so that quick text arrives in batches. Each batch is one chunk. When a turn
    goes quiet after a batch, one comment follows, because WebKit on Linux can hold back the
    last chunk until another one arrives, and an approval request is often the last (BB-1518).

    With a *view*, each poll finds the session anew, because a client opens the stream of a
    saved conversation before the message that resumes it, under another id.
    """
    source = _Source(control_plane, session_id, view)
    turns = control_plane.running_turns
    cursor, idle, was_woken = window.after, 0, False
    is_batch_last = False
    live_id: str | None = session_id
    yield ": connected\n\n"
    await asyncio.sleep(_BUSY_PAUSE_SECONDS)
    session_ids = {session_id, await anyio.to_thread.run_sync(source.gateway_id)}
    with turns.bell(session_ids) as bell:
        while True:
            if await request.is_disconnected():
                live_id = await anyio.to_thread.run_sync(source.live_session)
                await anyio.to_thread.run_sync(_handle_disconnect, control_plane, live_id)
                break
            bell.clear()  # First, so that it rings again for what comes after each look.
            # Asked before the poll: a turn records its last event before it stops running.
            is_running = any(turns.is_running(each) for each in session_ids)
            try:
                live_id, batch = await anyio.to_thread.run_sync(source.poll, cursor)
            except (GatewayProtocolError, GatewayUnavailableError):
                # The session was closed, or the runtime detached. The response has started,
                # so it ends with an event instead of an error.
                yield "event: closed\ndata: {}\n\n"
                break
            events = batch.get("events", [])
            if events:
                cursor, idle = events[-1]["sequence"], 0
                yield "".join(map(_format, events))
                is_batch_last = True
            if events or was_woken:
                was_woken = False
                await asyncio.sleep(_BUSY_PAUSE_SECONDS)
                continue
            if is_running:
                if is_batch_last:
                    is_batch_last = False
                    yield ": keepalive\n\n"
                    await asyncio.sleep(_BUSY_PAUSE_SECONDS)
                was_woken = await _wait(bell, window.poll_interval)
                continue
            is_idle = not _waits_for_approval(live_id)
            if is_idle and idle + 1 >= window.max_idle_cycles:
                break
            yield ": keepalive\n\n"
            await asyncio.sleep(_BUSY_PAUSE_SECONDS)
            was_woken = await _wait(bell, window.poll_interval)
            idle += is_idle and not was_woken


def _format(event: dict[str, Any]) -> str:
    return f"id: {event['sequence']}\nevent: {event['event_type']}\ndata: {json.dumps(event)}\n\n"


async def _wait(bell: asyncio.Event, seconds: float) -> bool:
    """Wait for some time at most, and return whether the bell rang before it was over."""
    if seconds <= 0.0:
        await asyncio.sleep(0)
        return False
    with contextlib.suppress(TimeoutError):
        return await asyncio.wait_for(bell.wait(), timeout=seconds)
    return False
