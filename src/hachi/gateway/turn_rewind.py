"""Rewind a session to just before one of its turns.

A send can ask to rewind the conversation to just before an earlier turn, which is
how an edited message replaces the turn it came from. The rewind runs inside
``AgentSession.chat`` while it holds the session's chat lock, right before the new
turn, so no other turn can start in between.

It checks everything that can refuse it first, so a refused rewind changes nothing.
Then it deletes the transcript rows, cuts the in-memory history, and clears what the
removed turns left behind: the memory prefetch, runs waiting on them, and the title
when the first turn goes. Facts already saved to long-term memory, spend, and what
tools already did stay as they are.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from hachi.core.errors import RewindError
from hachi.core.events import SESSION_REWOUND, now_iso
from hachi.core.llm import Message
from hachi.core.runtime.state import RunStatus
from hachi.core.runtime.store import RunStateStore
from hachi.core.runtime.waits import get_wait_registry

if TYPE_CHECKING:
    from collections.abc import Sequence
    from collections.abc import Set as AbstractSet

    from hachi.core.agent import ExecutionLoop, TurnContext
    from hachi.core.memory import MemoryManager, TurnCheckpoint
    from hachi.core.sessions import SessionStore
    from hachi.gateway.turns import TurnRequest

logger = logging.getLogger(__name__)

# The most turns a session remembers for rewinding, and the most transcript
# messages a rebuilt history keeps (the same as resuming a session).
_MAX_TURNS = 500
_REBUILD_MESSAGES = 40


@dataclass(frozen=True)
class TurnMark:
    """Where one completed turn starts, so a rewind can cut there.

    Attributes:
        turn_id: The turn's id.
        user_message: The turn's user message, the object itself in memory's history.
        first_row_id: The transcript row of that user message.
        checkpoint: Memory's state when the turn started.
    """

    turn_id: str
    user_message: Message
    first_row_id: int
    checkpoint: TurnCheckpoint


class TurnLog:
    """A session's recent turns, oldest first, and the ids of turns rewound away.

    Only the session's turn thread uses it, while holding the session's chat lock.
    """

    def __init__(self, max_turns: int = _MAX_TURNS) -> None:
        """Keep at most *max_turns* turns, and as many rewound ids."""
        self._max_turns = max_turns
        self._marks: list[TurnMark] = []
        self._rewound: dict[str, None] = {}

    def record(self, mark: TurnMark) -> None:
        """Add a completed turn, forgetting the oldest beyond the limit."""
        self._marks.append(mark)
        del self._marks[: -self._max_turns]

    def from_turn(self, turn_id: str) -> list[TurnMark]:
        """Return the turn *turn_id* and every turn after it, or [] if it isn't here."""
        for index, mark in enumerate(self._marks):
            if mark.turn_id == turn_id:
                return self._marks[index:]
        return []

    def drop(self, marks: Sequence[TurnMark]) -> None:
        """Forget *marks*, the last turns in the log, and remember they were rewound."""
        del self._marks[len(self._marks) - len(marks) :]
        for mark in marks:
            self._rewound[mark.turn_id] = None
        for turn_id in list(self._rewound)[: -self._max_turns]:
            del self._rewound[turn_id]

    def was_rewound(self, turn_id: str) -> bool:
        """Return whether a rewind already removed *turn_id*."""
        return turn_id in self._rewound


class TurnRewindMixin:
    """AgentSession's side of rewinding: record each turn, and cut back to one."""

    loop: ExecutionLoop
    memory: MemoryManager
    _turn_log: TurnLog
    _session_store: SessionStore | None
    _session_id: str | None
    _title_generated: bool
    _prefetch_lock: threading.Lock
    _prefetch_results: dict[str, Any]
    _last_prefetch_turn_id: str | None
    _resumed_transcript: list[tuple[str, str]]

    if TYPE_CHECKING:

        def _daily_cap_exceeded(self) -> str | None: ...

        def _emit_event(self, event_name: str, payload: dict[str, Any] | None = None) -> None: ...

    def _record_turn(
        self,
        turn_id: str,
        user_message: Message,
        first_row_id: int | None,
        checkpoint: TurnCheckpoint,
    ) -> None:
        """Remember where a turn that just completed starts.

        A turn without a transcript row id can't be rewound to, so it isn't recorded.
        """
        if first_row_id is not None:
            self._turn_log.record(TurnMark(turn_id, user_message, first_row_id, checkpoint))

    def _run_turn_with_rollback(
        self,
        user_input: str,
        *,
        turn_id: str,
        turn_context: TurnContext,
    ) -> tuple[Message, TurnCheckpoint, str]:
        """Add *user_input*, run the loop, and roll back memory if the turn fails.

        Returns:
            ``(user_message, checkpoint, response)`` for the completed turn.
        """
        checkpoint = self.memory.capture_turn_checkpoint()
        user_message = self.loop.add_user_message(user_input)
        try:
            # loop.run() may return None (e.g. empty content path); normalize to str.
            response: str = self.loop.run(turn_context=turn_context) or ""
        except Exception:
            self._rollback_failed_turn(turn_id, user_message, checkpoint)
            raise
        return user_message, checkpoint, response

    def _rollback_failed_turn(
        self,
        turn_id: str,
        user_message: Message | None,
        checkpoint: TurnCheckpoint,
    ) -> None:
        """Undo a failed turn from memory so a retry does not send it twice.

        Best effort: a rollback failure is logged and never masks the turn's error.
        """
        if not isinstance(user_message, Message):
            return
        try:
            earlier = None
            if not self.memory.check_rewind(user_message):
                earlier = self._committed_turns()
            self.memory.rewind_to(user_message, checkpoint, earlier=earlier)
        except (RewindError, sqlite3.Error, OSError):
            logger.warning(
                "Couldn't roll back failed turn %s from memory", turn_id, exc_info=True
            )

    def _committed_turns(self) -> list[Message] | None:
        """Return committed conversation turns to rebuild history after mid-turn compaction."""
        store, store_session_id = self._session_store, self._session_id
        if store is None or store_session_id is None:
            return None
        rows = store.get_session_messages(store_session_id, limit=_REBUILD_MESSAGES)
        pairs = [
            *self._resumed_transcript,
            *((str(row["role"]), str(row.get("content") or "")) for row in rows),
        ]
        return [
            Message(role=role, content=content)
            for role, content in pairs
            if role in {"user", "assistant"} and content
        ][-_REBUILD_MESSAGES:]

    def _rewind_for(self, turn: TurnRequest | None) -> None:
        """Rewind to just before the turn *turn* names, if it names one.

        Raises:
            RewindError: When the rewind can't run. Nothing has changed then.
        """
        if turn is None or turn.rewind_to is None:
            return
        removed = self._turn_log.from_turn(turn.rewind_to)
        if not removed:
            if self._turn_log.was_rewound(turn.rewind_to):
                return  # A retried send whose rewind already happened.
            raise RewindError(
                "Hachi can't go back to that message anymore. Send your change as a new message.",
                code="turn_not_found",
            )
        store, store_session_id = self._session_store, self._session_id
        if store is None or store_session_id is None:
            raise RewindError("This session keeps no transcript.", code="turn_not_found")
        cap_reason = self._daily_cap_exceeded()
        if cap_reason:
            raise RewindError(
                f"The message wasn't changed: {cap_reason}. "
                "Raise the daily spending limit or try again tomorrow.",
                code="daily_cap_reached",
            )
        target = removed[0]
        earlier = None
        if not self.memory.check_rewind(target.user_message):
            earlier = self._earlier_turns(store, store_session_id, target)

        remaining = store.rewind_transcript(
            store_session_id,
            first_message_id=target.first_row_id,
            turn_ids=[mark.turn_id for mark in removed],
            rewound_at=now_iso(),
        )
        self.memory.rewind_to(target.user_message, target.checkpoint, earlier=earlier)
        self._turn_log.drop(removed)
        self._forget_prefetch()
        self._cancel_waiting_runs(store_session_id, {mark.turn_id for mark in removed})
        if remaining == 0:
            self._title_generated = False
        self._emit_event(
            SESSION_REWOUND,
            {
                "turn_id": target.turn_id,
                "session_id": store_session_id,
                "removed_turns": len(removed),
            },
        )
        logger.info(
            "Rewound session %s to before turn %s (%d turns removed)",
            store_session_id,
            target.turn_id,
            len(removed),
        )

    def _earlier_turns(
        self, store: SessionStore, store_session_id: str, target: TurnMark
    ) -> list[Message]:
        """Return the conversation before *target*, to rebuild a compacted history from."""
        before = store.messages_before(store_session_id, target.first_row_id, _REBUILD_MESSAGES)
        pairs = [*self._resumed_transcript, *before]
        return [
            Message(role=role, content=content)
            for role, content in pairs
            if role in {"user", "assistant"} and content
        ][-_REBUILD_MESSAGES:]

    def _forget_prefetch(self) -> None:
        """Drop recall prefetched from a removed turn's message, so no turn uses it."""
        with self._prefetch_lock:
            self._prefetch_results.clear()
            self._last_prefetch_turn_id = None

    def _cancel_waiting_runs(self, store_session_id: str, turn_ids: AbstractSet[str]) -> None:
        """Cancel the waiting runs that the removed turns created."""
        try:
            with contextlib.closing(RunStateStore()) as runs:
                for run in runs.by_session(store_session_id):
                    if run.status is RunStatus.WAITING and run.payload.get("turn_id") in turn_ids:
                        get_wait_registry().disarm(run.run_id)
                        runs.upsert(
                            run.model_copy(
                                update={"status": RunStatus.CANCELLED, "updated_at": now_iso()}
                            )
                        )
        except (sqlite3.Error, OSError):
            # Best effort: the rewind has already happened, so a run left waiting is logged
            # instead of failing the send.
            logger.warning(
                "Couldn't cancel the runs of rewound turns in %s", store_session_id, exc_info=True
            )
