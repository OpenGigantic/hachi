"""Stream a session's runtime events to the client as Server-Sent Events.

``GET /sessions/{session_id}/stream`` returns this stream after it checks ownership and
that the session's events can be read.
"""

from __future__ import annotations

import asyncio
import functools
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass

import anyio
from fastapi import Request

from hachi.gateway._stream_wake import EventBusWakeSignal
from hachi.gateway.control_plane import (
    GatewayControlPlane,
    GatewayProtocolError,
    GatewayUnavailableError,
)


@dataclass(frozen=True, slots=True)
class StreamWindow:
    """Where the stream starts and how it waits while the session is idle."""

    after: int
    poll_interval: float
    max_idle_cycles: int
    interrupt_on_disconnect: bool = True


def _format_sse_event(event: dict[str, object]) -> str:
    """Serialize one session runtime event into an SSE frame."""
    return f"id: {event['sequence']}\nevent: {event['event_type']}\ndata: {json.dumps(event)}\n\n"


async def session_event_stream(
    control_plane: GatewayControlPlane, request: Request, session_id: str, window: StreamWindow
) -> AsyncIterator[str]:
    """Yield the session's events as they arrive, with keepalives while it is idle.

    Wakes immediately when the process ``EventBus`` publishes an event, falling back
    to ``window.poll_interval`` for keepalives and idle expiry. Ends after
    ``window.max_idle_cycles`` idle intervals, when the client disconnects (cancelling
    the active turn only when ``window.interrupt_on_disconnect`` is ``True``), or when
    the session closes.
    """
    cursor = window.after
    idle = 0
    deadline: float | None = None
    loop = asyncio.get_running_loop()
    wake = EventBusWakeSignal(session_id=session_id, name=f"sse-session-{session_id}")

    yield ": connected\n\n"
    try:
        while True:
            if await request.is_disconnected():
                if window.interrupt_on_disconnect:
                    await anyio.to_thread.run_sync(control_plane.interrupt, session_id)
                break

            wake.reset()
            try:
                batch = await anyio.to_thread.run_sync(
                    functools.partial(
                        control_plane.read_session_events,
                        session_id=session_id,
                        after=cursor,
                        limit=100,
                    )
                )
            except (GatewayProtocolError, GatewayUnavailableError):
                # Session was closed (or the runtime detached) mid-stream. The
                # response has already started, so end gracefully instead of
                # letting the exception abort the connection.
                yield "event: closed\ndata: {}\n\n"
                break

            events = batch.get("events", [])
            if events:
                idle = 0
                deadline = None
                for event in events:
                    cursor = event["sequence"]
                    yield _format_sse_event(event)
                continue

            if deadline is None or loop.time() >= deadline:
                idle += 1
                if idle >= window.max_idle_cycles:
                    break
                yield ": keepalive\n\n"
                if window.poll_interval <= 0.0:
                    deadline = None
                    continue
                deadline = loop.time() + window.poll_interval

            await wake.wait(max(0.0, deadline - loop.time()))
    finally:
        wake.close()
