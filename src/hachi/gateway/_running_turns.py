"""The sessions that answer a message now, and the event that ends a turn that fails."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections import Counter
from typing import TYPE_CHECKING, Any

from hachi.core.events import SESSION_CHAT_FAILED
from hachi.core.security import redact_secrets

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_LONGEST_REASON = 500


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


class RunningTurns:
    """Which sessions answer a message now, so that their streams don't wait for events."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: Counter[str] = Counter()
        self._bells: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()

    @contextlib.contextmanager
    def answer(self, session_ids: set[str]) -> Iterator[None]:
        """Mark a session as busy while the block answers a message.

        Args:
            session_ids: The ids that clients may use for the session.
        """
        with self._lock:
            self._running.update(session_ids)
            for loop, bell in self._bells:
                with contextlib.suppress(RuntimeError):  # The loop was closed.
                    loop.call_soon_threadsafe(bell.set)
        try:
            yield
        finally:
            with self._lock:
                self._running -= Counter(session_ids)  # Drops those that no longer run.

    def is_running(self, session_id: str | None) -> bool:
        """Return whether a session answers a message, or has one waiting."""
        with self._lock:
            return session_id in self._running

    @contextlib.contextmanager
    def bell(self) -> Iterator[asyncio.Event]:
        """Yield an event that is set whenever a session starts to answer a message."""
        entry = (asyncio.get_running_loop(), asyncio.Event())
        with self._lock:
            self._bells.add(entry)
        try:
            yield entry[1]
        finally:
            with self._lock:
                self._bells.discard(entry)
