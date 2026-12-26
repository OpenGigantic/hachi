"""Hachi Cockpit synchronous SSE stream reader.

Provides ``stream_events``, a generator that consumes the gateway's
Server-Sent Events stream at ``GET /sessions/{session_id}/stream``
and yields typed ``RuntimeEvent`` objects.

The generator is cancellable via a ``threading.Event``::

    stop = threading.Event()
    for event in stream_events(client, session_id, stop_event=stop):
        handle(event)
    # In another thread: stop.set()

The generator stops cleanly when:
  - The server closes the connection (stream ends).
  - ``stop_event`` is set before or during streaming.
  - The generator is garbage-collected / ``.close()`` is called.

Mirror of ``frontend/src/lib/data/sse.ts`` parsing logic:
  - Bytes are decoded as one UTF-8 stream, so a character split across chunks arrives whole.
  - Lines starting with ``:`` are comments/keepalives and are skipped.
  - Blank lines dispatch the current accumulated frame.
  - Fields: ``id``, ``event``, ``data``, ``retry`` (others ignored).
  - Multi-line ``data:`` values are joined with newlines.
"""

from __future__ import annotations

import codecs
import contextlib
import json
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import httpx

from hachi.client.gateway import GatewayClient, GatewayError

if TYPE_CHECKING:
    import threading
    from collections.abc import Generator, Iterator

# What a frame's data can raise when it isn't the gateway's envelope object: ValueError
# when it isn't JSON or a field won't convert, AttributeError when the JSON isn't an
# object, TypeError when a field has the wrong JSON type, and OverflowError for an
# infinite sequence number (BB-181).
_NOT_AN_ENVELOPE = (AttributeError, OverflowError, TypeError, ValueError)

_PAGE = 500  # The most events that the gateway returns at once.


@dataclass(frozen=True, slots=True)
class RuntimeEvent:
    """A parsed runtime event from the SSE stream.

    ``sequence``:   monotonically increasing gateway event id.
    ``event_type``: domain event name, e.g. ``text.stream.delta``.
    ``payload``:    raw event payload dict.
    ``time``:       ISO-8601 timestamp string from the gateway envelope.
    ``turn_id``:    the turn the event belongs to, or None between turns.
    """

    sequence: int
    event_type: str
    payload: dict[str, Any]
    time: str
    turn_id: str | None = None

    @classmethod
    def from_envelope(cls, envelope: dict[str, Any], default_type: str = "message") -> RuntimeEvent:
        """Read the gateway's envelope of an event.

        Args:
            envelope: One event, from the stream or from ``GET /sessions/{id}/events``.
            default_type: The event type when the envelope has none.
        """
        return cls(
            sequence=int(envelope.get("sequence") or 0),
            event_type=str(envelope.get("event_type") or default_type),
            payload=dict(envelope.get("payload") or {}),
            time=str(envelope.get("time") or ""),
            turn_id=str(envelope.get("turn_id") or "") or None,
        )


@dataclass(frozen=True, slots=True)
class StreamQuery:
    """The query of a stream request.

    ``after``:           sequence number to resume from (last seen event id).
    ``poll_interval``:   how often, in seconds, the gateway checks for new events.
    ``max_idle_cycles``: how many empty polls the gateway allows before it ends the stream.
    """

    after: int = 0
    poll_interval: float = 1.0
    max_idle_cycles: int = 30


class _LineReader:
    """Split a byte stream into lines, decoding UTF-8 across chunk boundaries (BB-180)."""

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buffer = ""

    def feed(self, chunk: bytes) -> list[str]:
        """Return the lines this chunk completes, without their line endings."""
        *lines, self._buffer = (self._buffer + self._decoder.decode(chunk)).split("\n")
        return [line.removesuffix("\r") for line in lines]


@dataclass
class _Frame:
    """The fields of the SSE frame being read, until a blank line dispatches it."""

    id: str | None = None
    name: str = "message"
    data: list[str] = field(default_factory=list)

    def add_line(self, line: str) -> RuntimeEvent | None:
        """Apply one line of the stream, and return the event a blank line dispatches."""
        if line == "":
            return self.dispatch()
        if line.startswith(":"):
            return None  # a comment or keepalive
        name, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if name == "id":
            self.id = value
        elif name == "event":
            self.name = value
        elif name == "data":
            self.data.append(value)
        # Other fields, such as retry, are ignored.
        return None

    def dispatch(self) -> RuntimeEvent | None:
        """Return the event for the frame read so far, if it has a field, and start a new frame."""
        has_field = bool(self.data) or self.name != "message" or self.id is not None
        event = self._to_event() if has_field else None
        self.id, self.name, self.data = None, "message", []
        return event

    def _to_event(self) -> RuntimeEvent:
        """Read the gateway's envelope from the frame's data, keeping what it could read."""
        event = RuntimeEvent(0, self.name, {}, "")
        with contextlib.suppress(*_NOT_AN_ENVELOPE):
            event = RuntimeEvent.from_envelope(json.loads("\n".join(self.data)), self.name)
        # The frame's id field, when it's a number, is the sequence.
        if self.id is not None:
            with contextlib.suppress(ValueError):
                event = replace(event, sequence=int(self.id))
        return event


def _parse_sse_frames(
    byte_iter: Generator[bytes, None, None],
    stop_event: threading.Event | None,
) -> Iterator[RuntimeEvent]:
    """Parse SSE byte stream into ``RuntimeEvent`` objects.

    Mirrors the TypeScript ``streamSSE`` parser exactly:
    - Comment lines (starting with ``:``) are ignored.
    - Blank lines dispatch the accumulated frame.
    - ``id``, ``event``, ``data`` fields are accumulated per frame.
    - The ``data`` field is assumed to contain a JSON envelope with shape
      ``{sequence, event_type, payload, time, turn_id}`` (the gateway's
      ``GatewayEventPayload``); a frame whose data isn't one still yields an event.
    """
    reader = _LineReader()
    frame = _Frame()
    for chunk in byte_iter:
        if stop_event and stop_event.is_set():
            return
        for line in reader.feed(chunk):
            if (event := frame.add_line(line)) is not None:
                yield event
    # The stream ended: dispatch the last frame, as the TypeScript parser does.
    if (event := frame.dispatch()) is not None:
        yield event


def stream_events(
    client: GatewayClient,
    session_id: str,
    query: StreamQuery | None = None,
    stop_event: threading.Event | None = None,
) -> Iterator[RuntimeEvent]:
    """Stream typed ``RuntimeEvent`` objects from the gateway SSE endpoint.

    ``GET /sessions/{session_id}/stream`` with the cursor and timing in ``query``.

    Args:
        client: A configured ``GatewayClient``. The stream uses its ``httpx.Client``
            directly, with no read timeout, only the client's connection timeout.
        session_id: The gateway session to subscribe to.
        query: Where to resume and how the gateway paces the stream; the defaults
            of ``StreamQuery`` when omitted.
        stop_event: When set, the generator stops cleanly at the next chunk.

    Raises:
        GatewayError: On HTTP errors or transport failures.
    """
    query = query or StreamQuery()
    # The stream shares the client's connection pool and base URL.
    http_client = client._get_client()
    url = f"/sessions/{session_id}/stream"
    params: dict[str, str | int | float] = {
        "after": query.after,
        "poll_interval": query.poll_interval,
        "max_idle_cycles": query.max_idle_cycles,
    }

    try:
        with http_client.stream(
            "GET",
            url,
            params=params,
            headers={"Accept": "text/event-stream"},
            timeout=None,  # streaming: no read timeout
        ) as response:
            if response.status_code != 200:
                raise GatewayError(f"SSE {url} → {response.status_code}", response.status_code)
            yield from _parse_sse_frames(_iter_chunks(response, stop_event), stop_event)
    except GatewayError:
        raise
    except httpx.RequestError as exc:
        raise GatewayError(f"SSE {url} request failed: {exc}") from exc


def follow_events(
    client: GatewayClient,
    session_id: str,
    *,
    after: int = 0,
    stop_event: threading.Event,
    pause_seconds: float = 1.0,
) -> Iterator[RuntimeEvent]:
    """Yield a session's events until *stop_event* is set.

    The gateway ends a stream that has been quiet for a while, but a turn can stay quiet
    for longer. This opens the stream again after the last event it had.

    Args:
        client: A configured ``GatewayClient``.
        session_id: The gateway session to subscribe to.
        after: The sequence number to start after.
        stop_event: Ends the iteration at the next chunk, or during a pause.
        pause_seconds: How long to wait before the stream is opened again.

    Raises:
        GatewayError: On HTTP errors or transport failures.
    """
    while not stop_event.is_set():
        for event in stream_events(client, session_id, StreamQuery(after=after), stop_event):
            after = max(after, event.sequence)
            yield event
        stop_event.wait(pause_seconds)


def saved_events(client: GatewayClient, session_id: str) -> list[RuntimeEvent]:
    """Return every event of a saved conversation, oldest first.

    Args:
        client: A configured ``GatewayClient``.
        session_id: Either id of the conversation.

    Raises:
        GatewayError: On HTTP errors or transport failures.
    """
    events: list[RuntimeEvent] = []
    while True:
        after = events[-1].sequence if events else 0
        path = f"/sessions/{session_id}/events"
        page = client._get(path, after=after, limit=_PAGE) or {}
        batch = [RuntimeEvent.from_envelope(envelope) for envelope in page.get("events", [])]
        events += batch
        if len(batch) < _PAGE:
            return events


def _iter_chunks(
    response: httpx.Response,
    stop_event: threading.Event | None,
) -> Generator[bytes, None, None]:
    """Yield raw byte chunks from an httpx streaming response."""
    for chunk in response.iter_bytes():
        if stop_event and stop_event.is_set():
            return
        if chunk:
            yield chunk
