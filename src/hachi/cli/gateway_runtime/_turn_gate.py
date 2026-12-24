"""Lets messages in while the gateway runs, and waits for the last ones when it stops."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from hachi.gateway.control_plane import GatewayUnavailableError

_REFUSAL = "Hachi is stopping, so it didn't start on this. Try again when it runs."


class TurnGate:
    """Counts the messages that have come in and aren't answered yet."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._inside = 0
        self._closed_at: float | None = None
        self._when_closed: list[Callable[[], None]] = []

    @property
    def is_closed(self) -> bool:
        """Whether Hachi is stopping."""
        return self._closed_at is not None

    def check(self) -> None:
        """Raise if Hachi is stopping.

        Raises:
            GatewayUnavailableError: It is. The client gets a 503.
        """
        if self.is_closed:
            raise GatewayUnavailableError(_REFUSAL)

    @contextmanager
    def message(self) -> Iterator[None]:
        """Let one message in, which is inside until the block ends.

        Raises:
            GatewayUnavailableError: If Hachi is stopping.
        """
        with self._changed:
            self.check()
            self._inside += 1
        try:
            yield
        finally:
            with self._changed:
                self._inside -= 1
                self._changed.notify_all()

    def when_closed(self, tell: Callable[[], None]) -> None:
        """Call *tell* when Hachi stops, or now if it is stopping already."""
        with self._changed:
            self._when_closed.append(tell)
            if not self.is_closed:
                return
        tell()

    def close(self) -> None:
        """Let nothing in from now on."""
        with self._changed:
            if self._closed_at is not None:
                return
            self._closed_at = time.monotonic()
            waiting = list(self._when_closed)
        for tell in waiting:
            tell()

    def wait_until_empty(self, seconds: float) -> None:
        """Wait until every message that is inside has its answer.

        Args:
            seconds: How long to wait at most, counted from when the gate closed.
        """
        with self._changed:
            closed_at = time.monotonic() if self._closed_at is None else self._closed_at
            left = max(0.0, closed_at + seconds - time.monotonic())
            self._changed.wait_for(lambda: self._inside == 0, timeout=left)
