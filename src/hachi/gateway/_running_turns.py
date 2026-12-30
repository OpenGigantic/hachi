"""The messages that wait for an answer, and what a turn tells the request it belongs to."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from hachi.core.events import SESSION_CHAT_FAILED
from hachi.core.security import redact_secrets

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_LONGEST_REASON = 500


@dataclass(slots=True)
class TurnRequest:
    """A message that a client sent.

    Attributes:
        request_id: The client's own id for it, or None. The turn's first event names it, so
            that the client finds its turn before the answer arrives.
        turn_id: The turn that answers it, once that has started.
    """

    request_id: str | None = None
    turn_id: str | None = None


_request: ContextVar[TurnRequest | None] = ContextVar("hachi.turn_request", default=None)


def start_turn(turn_id: str) -> str | None:
    """Tell the request that this thread answers which turn does it.

    Args:
        turn_id: The turn that starts.

    Returns:
        The client's id for the request, or None if there is none.
    """
    request = _request.get()
    if request is None:
        return None
    request.turn_id = turn_id
    return request.request_id


@contextlib.contextmanager
def report_failure(
    emit: Callable[[str, dict[str, Any]], None],
    turn_id: str,
    read_totals: Callable[[], dict[str, Any]],
) -> Iterator[None]:
    """Emit the event that ends a turn when the block raises, and raise on.

    Args:
        emit: Records an event of the session.
        turn_id: The turn that the block runs.
        read_totals: Returns what the session has used by then, for the event.
    """
    try:
        yield
    except BaseException as exc:
        # `hachi.core.llm` loads this package, and `errors` needs `hachi.core.llm`.
        from hachi.gateway.errors import failed_turn_message

        reason, _ = redact_secrets(failed_turn_message(exc))
        error = {"turn_id": turn_id, "error": reason[:_LONGEST_REASON]}
        emit(SESSION_CHAT_FAILED, {**error, **read_totals()})
        raise


@dataclass(frozen=True, slots=True)
class _Bell:
    """What wakes a stream that waits, from any thread.

    Attributes:
        session_ids: The ids of the session that the stream follows.
        loop: The event loop that the stream runs on.
        event: Set to wake the stream, which clears it before it looks for events.
    """

    session_ids: frozenset[str]
    loop: asyncio.AbstractEventLoop
    event: asyncio.Event

    def ring(self) -> None:
        """Wake the stream, unless it has yet to answer an earlier ring.

        It clears the event before it looks at the turns and the log, so a stream whose event
        is still set finds what is there now. That spares most calls to the loop in quick text.
        """
        if self.event.is_set():
            return
        with contextlib.suppress(RuntimeError):  # The loop was closed.
            self.loop.call_soon_threadsafe(self.event.set)


class RunningTurns:
    """Which sessions answer a message now, and the bells that wake their streams."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: Counter[str] = Counter()
        self._held: dict[tuple[str, str], tuple[threading.Lock, int]] = {}
        self._bells: set[_Bell] = set()

    @contextlib.contextmanager
    def answer(self, session_ids: set[str], request_id: str | None) -> Iterator[TurnRequest]:
        """Mark a session as busy while the block answers a message in this thread.

        Args:
            session_ids: The ids that clients may use for the session.
            request_id: The client's own id for the message, or None.
        """
        request = TurnRequest(request_id)
        token = _request.set(request)
        with self._lock:
            self._running.update(session_ids)
            for bell in self._bells:
                bell.ring()
        try:
            yield request
        finally:
            _request.reset(token)
            with self._lock:
                self._running -= Counter(session_ids)  # Drops those that no longer run.

    @contextlib.contextmanager
    def hold(self, session_id: str, request_id: str) -> Iterator[None]:
        """Make a repeated request wait until the first one with its id has the answer.

        Args:
            session_id: The live session.
            request_id: The client's own id for the message. An empty one holds nothing.
        """
        if not request_id:
            yield
            return
        key = (session_id, request_id)
        with self._lock:
            lock, waiting = self._held.get(key, (threading.Lock(), 0))
            self._held[key] = lock, waiting + 1
        try:
            with lock:
                yield
        finally:
            with self._lock:
                lock, waiting = self._held.pop(key)
                if waiting > 1:
                    self._held[key] = lock, waiting - 1

    def is_running(self, session_id: str | None) -> bool:
        """Return whether a session answers a message, or has one waiting."""
        with self._lock:
            return session_id in self._running

    @contextlib.contextmanager
    def bell(self, session_ids: set[str]) -> Iterator[asyncio.Event]:
        """Yield an event that wakes the stream of a session.

        It is set for each event that the session records, and whenever any session starts to
        answer a message.

        Args:
            session_ids: The ids that the session may record its events under.
        """
        bell = _Bell(frozenset(session_ids), asyncio.get_running_loop(), asyncio.Event())
        with self._lock:
            self._bells.add(bell)
        try:
            yield bell.event
        finally:
            with self._lock:
                self._bells.discard(bell)

    def note_event(self, session_id: str) -> None:
        """Wake the streams of a session, because its log has a new event.

        This runs for every piece of text, in the thread that recorded it. Call it after the
        event is in the log, so that a stream that wakes finds it.
        """
        with self._lock:
            for bell in self._bells:
                if session_id in bell.session_ids:
                    bell.ring()
