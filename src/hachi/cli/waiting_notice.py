"""Tells the user that Hachi is waiting for the model, when an answer takes long."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from types import TracebackType
from typing import Any, Self

from hachi.core.events import TEXT_STREAM, THINKING, TOOL_CALL_STARTED, USAGE_UPDATED

_FIRST_NOTICE_SECONDS = 10.0
_REPEAT_SECONDS = 30.0

# The events that say the model has started to answer.
_ANSWERED = (TEXT_STREAM, TOOL_CALL_STARTED, USAGE_UPDATED)


class WaitingNotice:
    """Repeats a notice while the model stays silent.

    Use it as a context manager around the turn, and pass ``on_event`` to the session.
    It owns one thread, which ends with the context.
    """

    def __init__(
        self,
        say: Callable[[str], None],
        *,
        first_after: float = _FIRST_NOTICE_SECONDS,
        repeat_every: float = _REPEAT_SECONDS,
    ) -> None:
        """Set where the notice goes and when.

        Args:
            say: Shows one line to the user.
            first_after: Seconds of silence before the first notice.
            repeat_every: Seconds between two notices.
        """
        self._say = say
        self._first_after = first_after
        self._repeat_every = repeat_every
        self._changed = threading.Condition()
        self._waiting_since: float | None = None
        self._next_at = 0.0
        self._closed = False
        self._thread = threading.Thread(target=self._watch, name="waiting-notice", daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        with self._changed:
            self._closed = True
            self._changed.notify()
        self._thread.join()

    def on_event(self, event_type: str, _data: dict[str, Any]) -> None:
        """Start the wait when Hachi asks the model, and end it when the model answers."""
        if event_type != THINKING and event_type not in _ANSWERED:
            return
        with self._changed:
            now = time.monotonic()
            self._waiting_since = now if event_type == THINKING else None
            self._next_at = now + self._first_after
            self._changed.notify()

    def _watch(self) -> None:
        with self._changed:
            while not self._closed:
                if self._waiting_since is None:
                    self._changed.wait()
                    continue
                now = time.monotonic()
                if now < self._next_at:
                    self._changed.wait(self._next_at - now)
                    continue
                self._next_at = now + self._repeat_every
                self._say(
                    f"Hachi is waiting for the model to answer ({now - self._waiting_since:.0f} "
                    "seconds so far). Press Ctrl+C to stop."
                )
