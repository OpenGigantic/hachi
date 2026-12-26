"""Rewind a session to just before one of its turns.

A send can ask to rewind the conversation to just before an earlier turn, which is
how an edited message replaces the turn it came from. The rewind runs inside
``AgentSession.chat`` while it holds the session's chat lock, right before the new
turn, so no other turn can start in between.

The turn can be one that an earlier agent of the conversation ran, before a restart for
example. The transcript knows those.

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

from hachi.core.agent import without_declined
from hachi.core.errors import RewindError
from hachi.core.events import SESSION_REWOUND, now_iso
from hachi.core.llm import Message
from hachi.core.memory import TurnCheckpoint, separate_questions
from hachi.core.runtime.state import RunStatus
from hachi.core.runtime.store import RunStateStore
from hachi.core.runtime.waits import get_wait_registry

if TYPE_CHECKING:
    from collections.abc import Sequence
    from collections.abc import Set as AbstractSet

    from hachi.core.memory import MemoryManager
    from hachi.core.sessions import SessionStore
    from hachi.gateway.turns import TurnRequest

logger = logging.getLogger(__name__)

# The most turns a session remembers for rewinding, and the most transcript
# messages a rebuilt history keeps (the same as resuming a session).
_MAX_TURNS = 500
_REBUILD_MESSAGES = 40
# What a new agent for a saved conversation starts with.
_NEW_AGENT = TurnCheckpoint(
    active_skill=None,
    pending_compaction=False,
    pending_old_skill=None,
    skill_start_index=0,
    ledger_length=0,
    last_user_query="",
)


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
        """Forget *marks*, the session's last turns, and remember they were rewound.

        There can be more of them than the log has, if another agent ran the first ones.
        """
        del self._marks[max(0, len(self._marks) - len(marks)) :]
        for mark in marks:
            self._rewound[mark.turn_id] = None
        for turn_id in list(self._rewound)[: -self._max_turns]:
            del self._rewound[turn_id]

    def was_rewound(self, turn_id: str) -> bool:
        """Return whether a rewind already removed *turn_id*."""
        return turn_id in self._rewound


class TurnRewindMixin:
    """AgentSession's side of rewinding: record each turn, and cut back to one."""

    memory: MemoryManager
    _turn_log: TurnLog
    _session_store: SessionStore | None
    _session_id: str | None
    _title_generated: bool
    _prefetch_lock: threading.Lock
    _prefetch_results: dict[str, Any]
    _last_prefetch_turn_id: str | None
    _resumed_transcript: list[tuple[str, str]]
    _resumed_from: str | None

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

    def _rewind_for(self, turn: TurnRequest | None) -> None:
        """Rewind to just before the turn *turn* names, if it names one.

        Raises:
            RewindError: When the rewind can't run. Nothing has changed then.
        """
        if turn is None or turn.rewind_to is None:
            return
        removed = self._turns_from(turn.rewind_to)
        if not removed:
            if self._was_rewound(turn.rewind_to):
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

    def _turns_from(self, turn_id: str) -> list[TurnMark]:
        """Return the turn *turn_id* and every later one, or [] if the session hasn't got it.

        The transcript knows the turns that an earlier agent of this session ran (BB-1105).
        Their messages aren't in this agent's history, so that is built again.
        """
        store, session_id = self._session_store, self._session_id
        if (marks := self._turn_log.from_turn(turn_id)) or store is None or session_id is None:
            return marks
        return [
            TurnMark(turn, Message(role="user", content=""), row_id, _NEW_AGENT)
            for turn, row_id in store.read_turns_from(session_id, turn_id)
        ]

    def _was_rewound(self, turn_id: str) -> bool:
        store, session_id = self._session_store, self._session_id
        return self._turn_log.was_rewound(turn_id) or (
            store is not None and session_id is not None and store.was_rewound(session_id, turn_id)
        )

    def _earlier_turns(
        self, store: SessionStore, store_session_id: str, target: TurnMark
    ) -> list[Message]:
        """Return the conversation before *target*, to rebuild the history from.

        An agent that carries on in the row it resumed from has the resumed messages in that
        row, so they count once (BB-1060).
        """
        before = store.messages_before(store_session_id, target.first_row_id, _REBUILD_MESSAGES)
        same_row = self._resumed_from == store_session_id
        pairs = before if same_row else [*self._resumed_transcript, *before]
        earlier = [
            Message(role=role, content=content)
            for role, content in pairs
            if role in {"user", "assistant"} and content
        ]
        return separate_questions(without_declined(earlier))[-_REBUILD_MESSAGES:]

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
