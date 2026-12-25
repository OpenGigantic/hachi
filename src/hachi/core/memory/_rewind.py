"""Cut a MemoryManager's history back to just before one of the user's turns.

A rewind removes a turn's user message and everything after it, and puts back the
skill and task ledger the memory had when that turn started. The caller holds the
session's chat lock, so no turn can compact the history meanwhile; the only other
writer is a background compaction summary, which takes ``_history_lock`` too.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.errors import RewindError

if TYPE_CHECKING:
    import threading
    from collections.abc import Sequence

    from hachi.core.llm import Message
    from hachi.core.memory._session import TaskRecord

_SUMMARY_PENDING = "Hachi is still summarizing earlier messages. Try again in a moment."


@dataclass(frozen=True)
class TurnCheckpoint:
    """The memory state right before a turn's user message was added.

    Attributes:
        active_skill: The skill that was active.
        pending_compaction: Whether a skill switch was waiting to compact history.
        pending_old_skill: The skill that switch would compact away.
        skill_start_index: Where in history the active skill's messages began.
        ledger_length: How many task records the ledger held.
        last_user_query: The most recent user query.
    """

    active_skill: str | None
    pending_compaction: bool
    pending_old_skill: str | None
    skill_start_index: int
    ledger_length: int
    last_user_query: str


def _position(history: Sequence[Message], message: Message) -> int | None:
    """Return where *message* itself sits in *history*: messages compare by value."""
    for index, candidate in enumerate(history):
        if candidate is message:
            return index
    return None


class HistoryRewindMixin:
    """Gives MemoryManager the ability to rewind to just before a turn."""

    _history: list[Message]
    _history_lock: threading.Lock
    _task_ledger: list[TaskRecord]
    _active_skill: str | None
    _pending_compaction: bool
    _pending_old_skill: str | None
    _skill_start_index: int
    _last_user_query: str
    _compaction_in_flight: bool
    _request: Message | None
    _summed_up_ahead: list[Message]
    _notes_asked: bool
    _COMPACTION_PLACEHOLDER_SENTINEL: str

    def capture_turn_checkpoint(self) -> TurnCheckpoint:
        """Return the state a rewind to the turn about to start puts back."""
        # MemoryManager sets the two pending-compaction fields only at the first skill
        # switch, so they may not exist yet.
        return TurnCheckpoint(
            active_skill=self._active_skill,
            pending_compaction=getattr(self, "_pending_compaction", False),
            pending_old_skill=getattr(self, "_pending_old_skill", None),
            skill_start_index=self._skill_start_index,
            ledger_length=len(self._task_ledger),
            last_user_query=self._last_user_query,
        )

    def check_rewind(self, user_message: Message) -> bool:
        """Check that a rewind to just before *user_message* can run now.

        Args:
            user_message: The user message that starts the turn to remove.

        Returns:
            True when the message is still in history, so the rewind cuts there.
            False when compaction already removed it, or summed up a part of its turn
            before it, so the rewind needs the earlier turns to rebuild history from.

        Raises:
            RewindError: ``memory_busy`` while a compaction summary is being written
                that covers messages the rewind would remove.
        """
        with self._history_lock:
            return self._cut_point(user_message) is not None

    def rewind_to(
        self,
        user_message: Message,
        checkpoint: TurnCheckpoint,
        *,
        earlier: Sequence[Message] | None = None,
    ) -> None:
        """Remove *user_message* and everything after it, and restore *checkpoint*.

        Args:
            user_message: The user message that starts the turn to remove.
            checkpoint: The state captured when that turn started.
            earlier: The conversation before that turn, to rebuild history from when
                compaction already removed *user_message*.

        Raises:
            RewindError: ``memory_busy`` as in :meth:`check_rewind`, or
                ``turn_not_found`` when the message is gone and *earlier* is missing.
                History is unchanged in both cases.
        """
        with self._history_lock:
            cut = self._cut_point(user_message)
            if cut is not None:
                self._history = self._history[:cut]
            elif earlier is not None:
                self._history = list(earlier)
            else:
                raise RewindError(
                    "That message is no longer in Hachi's memory.", code="turn_not_found"
                )
            self._restore(checkpoint)

    def _cut_point(self, user_message: Message) -> int | None:
        """Return where to cut for *user_message*, or None when a cut can't undo its turn.

        The caller holds the lock.
        """
        cut = _position(self._history, user_message)
        if _position(self._summed_up_ahead, user_message) is not None:
            cut = None  # What the turn did is also in a checkpoint above its message.
        if not self._compaction_in_flight:
            return cut
        # A summary in progress covers the messages dropped before its placeholder,
        # and it lands in the first placeholder it finds. Cutting that placeholder away,
        # or a turn it already covers, could put removed turns back in a summary.
        placeholder = next(
            (
                index
                for index, message in enumerate(self._history)
                if isinstance(message.content, str)
                and self._COMPACTION_PLACEHOLDER_SENTINEL in message.content
            ),
            None,
        )
        if cut is None or (placeholder is not None and placeholder >= cut):
            raise RewindError(_SUMMARY_PENDING, code="memory_busy")
        return cut

    def _restore(self, checkpoint: TurnCheckpoint) -> None:
        """Put back the state *checkpoint* recorded (lock held)."""
        self._active_skill = checkpoint.active_skill
        self._pending_compaction = checkpoint.pending_compaction
        self._pending_old_skill = checkpoint.pending_old_skill
        self._skill_start_index = min(checkpoint.skill_start_index, len(self._history))
        del self._task_ledger[checkpoint.ledger_length :]
        self._last_user_query = checkpoint.last_user_query
        self._request = None
        self._notes_asked = False
