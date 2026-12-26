"""How long a turn and one of its tool calls may take.

Every call has the same limit, unless its tool keeps an eye on the time itself and asks for
more with :func:`take_time`.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

    from hachi.core.security import TurnApprovals

# What a tool leaves of its turn, so that the model can still answer with the result.
_ANSWER_SECONDS = 60.0
# What a tool gets to return its result once the time that it asked for is over.
_RETURN_SECONDS = 5.0


class TurnTime:
    """When a turn runs out of time, which stands still while the turn waits for a person."""

    def __init__(self, seconds: float, approvals: TurnApprovals | None = None) -> None:
        """Start the time of a turn.

        Args:
            seconds: How long the turn may work, or 0 for no limit.
            approvals: Knows how long the turn has waited for a person, if it can ask one.
        """
        self._ends_at = time.monotonic() + seconds if seconds > 0 else None
        self._approvals = approvals

    @property
    def ends_at(self) -> float | None:
        """When the turn ends on the monotonic clock, or None if it has no limit."""
        if self._ends_at is None or self._approvals is None:
            return self._ends_at
        return self._ends_at + self._approvals.waited_seconds()

    def add(self, seconds: float) -> None:
        """Let the turn go on for *seconds* longer."""
        if self._ends_at is not None:
            self._ends_at += seconds


class ToolTime:
    """The time limit of one tool call.

    The tool's thread writes ``needed_until``, and the turn's thread reads it. The turn sets
    ``given_up`` once it waits no longer for the call.
    """

    def __init__(self, limit: float, turn: TurnTime) -> None:
        """Create the limit of a call.

        Args:
            limit: The usual limit in seconds, or 0 for none.
            turn: The time of the turn, which the call can't outlast.
        """
        self.limit = limit
        self.turn = turn
        self.needed_until = 0.0
        self.given_up = threading.Event()

    def take(self, seconds: float) -> float:
        """Allow the call to take *seconds* from now, and return how many the turn has left."""
        now = time.monotonic()
        if (turn_ends_at := self.turn.ends_at) is not None:
            left = max(0.0, turn_ends_at - now)
            seconds = min(seconds, left - min(_ANSWER_SECONDS, left / 5))
        self.needed_until = now + seconds + _RETURN_SECONDS
        return seconds


_current: ContextVar[ToolTime | None] = ContextVar("hachi.tool_time", default=None)


@contextmanager
def tool_time(limit: ToolTime) -> Iterator[None]:
    """Let the tool that runs in this block, on this thread, change its *limit*."""
    token = _current.set(limit)
    try:
        yield
    finally:
        _current.reset(token)


def take_time(seconds: float) -> float:
    """Ask for *seconds* for the tool call on this thread, and return how many it gets.

    The answer can be shorter, because the call has to end before its turn does. A tool that
    asks must return by itself when that time is over.
    """
    limit = _current.get()
    return seconds if limit is None else limit.take(seconds)
