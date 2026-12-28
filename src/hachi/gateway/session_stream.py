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

# How often a stream looks for more events after a batch arrives. Text arrives in small pieces.
_BUSY_PAUSE_SECONDS = 0.05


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
    and neither is one whose approval request waits for a person. While a turn runs with no
    new events, the stream waits on the running-turns bell for up to ``poll_interval``.

    With a *view*, each poll finds the session anew, because a client opens the stream of a
    saved conversation before the message that resumes it, under another id.
    """
    source = _Source(control_plane, session_id, view)
    turns = control_plane.running_turns
    cursor, idle = window.after, 0
    live_id: str | None = session_id
    yield ": connected\n\n"
    with turns.bell() as bell:
        while True:
            if await request.is_disconnected():
                live_id = await anyio.to_thread.run_sync(source.live_session)
                await anyio.to_thread.run_sync(_handle_disconnect, control_plane, live_id)
                break
            # Asked before the poll: a turn records its last event before it stops running.
            is_running = turns.is_running(session_id) or turns.is_running(live_id)
            bell.clear()
            try:
                live_id, batch = await anyio.to_thread.run_sync(source.poll, cursor)
            except (GatewayProtocolError, GatewayUnavailableError):
                # The session was closed, or the runtime detached. The response has started,
                # so it ends with an event instead of an error.
                yield "event: closed\ndata: {}\n\n"
                break
            for event in batch.get("events", []):
                cursor, idle = event["sequence"], 0
                yield _format(event)
            if batch.get("events"):
                await asyncio.sleep(_BUSY_PAUSE_SECONDS)
                continue
            if is_running:
                await _wait(bell, window.poll_interval)
                continue
            idle += 0 if _waits_for_approval(live_id) else 1
            if idle >= window.max_idle_cycles:
                break
            yield ": keepalive\n\n"
            await _wait(bell, window.poll_interval)


def _format(event: dict[str, Any]) -> str:
    return f"id: {event['sequence']}\nevent: {event['event_type']}\ndata: {json.dumps(event)}\n\n"


async def _wait(bell: asyncio.Event, seconds: float) -> None:
    """Wait until a session starts to answer a message, or for some time at most."""
    if seconds <= 0.0:
        await asyncio.sleep(0)
        return
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(bell.wait(), timeout=seconds)
