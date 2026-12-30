"""What a turn's tools changed in the memory, noted for the end of the turn.

A tool runs before the turn's message is logged, so it can't name that message as the
source of a fact. The turn does that once the message has an id.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator


@dataclass(slots=True)
class MemoryChanges:
    """The facts that one turn saved and forgot, and what it left to the calendar.

    Attributes:
        saved: The ids of the facts that a tool saved.
        added: Those of them that the memory didn't have before.
        has_forgotten: Whether a tool made Hachi forget something.
        has_reminder: Whether a tool set or canceled a reminder.
    """

    saved: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    has_forgotten: bool = False
    has_reminder: bool = False


_current: ContextVar[MemoryChanges | None] = ContextVar("hachi.memory_changes", default=None)


def current_changes() -> MemoryChanges | None:
    """Return what this turn collects its changes in, to pass it to a tool's thread."""
    return _current.get()


@contextmanager
def watch_memory(changes: MemoryChanges | None = None) -> Iterator[MemoryChanges]:
    """Collect what the tools change in the memory while the block runs.

    Args:
        changes: Add to these, on the thread of one of the turn's tools.
    """
    changes = changes or MemoryChanges()
    token = _current.set(changes)
    try:
        yield changes
    finally:
        _current.reset(token)


def note_saved_fact(fact_id: str, *, is_new: bool) -> str:
    """Note a fact that was saved, and return its id. A refusal is returned as it is.

    Args:
        fact_id: The fact's id, or why it wasn't saved.
        is_new: Whether the memory didn't have it before.
    """
    changes = _current.get()
    if changes is not None and ":" in fact_id and not fact_id.startswith("BLOCKED:"):
        changes.saved.append(fact_id)
        if is_new:
            changes.added.append(fact_id)
    return fact_id


def note_forgotten_fact() -> None:
    """Note that this turn made Hachi forget something."""
    changes = _current.get()
    if changes is not None:
        changes.has_forgotten = True


def note_reminder() -> None:
    """Note that this turn set or canceled a reminder, which then is no fact to save."""
    changes = _current.get()
    if changes is not None:
        changes.has_reminder = True
