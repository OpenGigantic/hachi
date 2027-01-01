"""Tells the user what Hachi is waiting for: the model, or an MCP server that is starting."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from types import TracebackType
from typing import Any, Self

from hachi.cli.activity_log import NO_REASON, TURNED_OFF
from hachi.core.events import (
    MCP_SERVER_FAILED,
    MCP_SERVER_READY,
    MCP_SERVER_STARTING,
    TEXT_STREAM,
    THINKING,
    TOOL_CALL_STARTED,
    USAGE_UPDATED,
)

_FIRST_NOTICE_SECONDS = 10.0
# A local server that works needs a little over 7 seconds.
_FIRST_SERVER_NOTICE_SECONDS = 8.0
_REPEAT_SECONDS = 30.0

# The events that say the model has started to answer.
_ANSWERED = (TEXT_STREAM, TOOL_CALL_STARTED, USAGE_UPDATED)


class WaitingNotice:
    """Repeats a notice while the model, or an MCP server that is starting, stays silent.

    Use it as a context manager around the turn, and pass ``on_event`` to the session.
    It owns one thread, which ends with the context.
    """

    def __init__(
        self,
        say: Callable[[str], None],
        *,
        first_after: float = _FIRST_NOTICE_SECONDS,
        server_after: float = _FIRST_SERVER_NOTICE_SECONDS,
        repeat_every: float = _REPEAT_SECONDS,
    ) -> None:
        """Set where the notice goes and when.

        Args:
            say: Shows one line to the user.
            first_after: Seconds of the model's silence before the first notice.
            server_after: Seconds that MCP servers get to start before the first notice.
            repeat_every: Seconds between two notices.
        """
        self._say = say
        self._first_after = first_after
        self._server_after = server_after
        self._repeat_every = repeat_every
        self._changed = threading.Condition()
        self._waiting_since: float | None = None
        self._next_at = 0.0
        self._starting: list[str] = []
        self._announced: set[str] = set()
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

    def on_event(self, event_type: str, data: dict[str, Any]) -> None:
        """Start a wait when Hachi asks for something, and end it when the answer is there."""
        with self._changed:
            if event_type == MCP_SERVER_STARTING:
                self._starting.append(data["server"])
                if len(self._starting) == 1:
                    self._wait_from_now(self._server_after)
            elif event_type in (MCP_SERVER_READY, MCP_SERVER_FAILED):
                self._server_ended(event_type, data)
            elif event_type == THINKING:
                self._wait_from_now(self._first_after)
            elif event_type in _ANSWERED:
                self._waiting_since = None

    def _wait_from_now(self, first_after: float) -> None:
        self._waiting_since = time.monotonic()
        self._next_at = self._waiting_since + first_after
        self._changed.notify()

    def _server_ended(self, event_type: str, data: dict[str, Any]) -> None:
        """Stop waiting for a server, and say so if it failed and that isn't obvious.

        That is the case after a wait that was announced, and if Hachi knows the cause.
        """
        name = data["server"]
        if name in self._starting:
            self._starting.remove(name)
            if not self._starting:
                self._waiting_since = None
        if event_type == MCP_SERVER_FAILED and (
            name in self._announced or data["reason"] not in (NO_REASON, *TURNED_OFF)
        ):
            reason = str(data["reason"]).rstrip(".")
            self._say(f"Hachi goes on without the MCP server '{name}': {reason}.")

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
                self._announced.update(self._starting)
                self._say(
                    f"Hachi is waiting for {self._awaited()} ({now - self._waiting_since:.0f} "
                    "seconds so far). Press Ctrl+C to stop."
                )

    def _awaited(self) -> str:
        """What Hachi waits for, as part of a sentence."""
        if not self._starting:
            return "the model to answer"
        names = " and ".join(f"'{name}'" for name in self._starting)
        return f"the MCP server{'s' if len(self._starting) > 1 else ''} {names} to start"
