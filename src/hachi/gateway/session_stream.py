"""Stream a session's runtime events to the client as Server-Sent Events.

``GET /sessions/{session_id}/stream`` returns this stream after it checks ownership and
that the session's events can be read.
"""

from __future__ import annotations

import asyncio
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


@dataclass(frozen=True, slots=True)
class StreamWindow:
    """Where the stream starts and how it waits while the session is idle."""

    after: int
    poll_interval: float
    max_idle_cycles: int


def _handle_disconnect(control_plane: GatewayControlPlane, session_id: str | None) -> None:
    """Interrupt the session's turn, unless it waits for an approval.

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
    disconnects (which also interrupts a turn that isn't waiting for an approval), or
    when the session closes.
    Polls while an approval request waits for a person don't count as idle.

    With a *view*, each poll finds the session anew, because a client opens the stream of a
    saved conversation before the message that resumes it, under another id.
    """
    source = _Source(control_plane, session_id, view)
    cursor = window.after
    idle = 0
    # Use asyncio.Event to avoid busy-polling.  The event is set
    # by a short-interval background task that acts as an adaptive timer
    # rather than a fixed sleep.  When the session just produced events we
    # wait only 50 ms (tight loop for incremental text); when idle we wait
    # up to poll_interval seconds, waking early if new events arrive.
    _wake = asyncio.Event()
    _wake.set()  # fire immediately on first iteration

    async def _poll_trigger() -> None:
        """Signal _wake whenever the session has events or at poll_interval."""
        while True:
            await asyncio.sleep(0.05)
            _wake.set()

    _trigger_task: asyncio.Task[None] = asyncio.create_task(_poll_trigger())

    yield ": connected\n\n"
    try:
        while True:
            # Wait for wake signal (set either on first tick or by trigger task).
            await _wake.wait()
            _wake.clear()

            if await request.is_disconnected():
                # On browser disconnect also cancel the server-side turn so the
                # worker thread stops as well as the coroutine awaiting it.
                live_id = await anyio.to_thread.run_sync(source.live_session)
                _handle_disconnect(control_plane, live_id)
                break
            try:
                live_id, batch = await anyio.to_thread.run_sync(source.poll, cursor)
            except (GatewayProtocolError, GatewayUnavailableError):
                # Session was closed (or the runtime detached) mid-stream. The
                # response has already started, so end gracefully instead of
                # letting the exception abort the connection.
                yield "event: closed\ndata: {}\n\n"
                break
            events = batch.get("events", [])
            if events:
                idle = 0
                for event in events:
                    cursor = event["sequence"]
                    yield (
                        f"id: {event['sequence']}\n"
                        f"event: {event['event_type']}\n"
                        f"data: {json.dumps(event)}\n\n"
                    )
            else:
                idle += 0 if _waits_for_approval(live_id) else 1
                if idle >= window.max_idle_cycles:
                    break
                yield ": keepalive\n\n"
                # Slow down the trigger task when idle to save CPU.
                await asyncio.sleep(max(0.0, window.poll_interval - 0.05))
    finally:
        _trigger_task.cancel()
        try:
            await _trigger_task
        except asyncio.CancelledError:
            pass
