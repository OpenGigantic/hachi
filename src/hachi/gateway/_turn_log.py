"""Log a finished turn, and hand what the user typed to the memory.

A request of the OpenAI-compatible API is the exception. Its client keeps the conversation
and sends all of it each time, so Hachi keeps nothing of it (BB-412).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.agent import TurnOutcome, turn_outcome
from hachi.core.memory import FactSource

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hachi.core.memory import MemoryChanges, MemoryManager, MemoryProvider
    from hachi.core.sessions import SessionStore

#: Where the requests of the OpenAI-compatible API come from.
REQUEST_SURFACE = "openai-api"


def is_kept(surface: str) -> bool:
    """Return whether Hachi keeps the messages that come from *surface*."""
    return surface != REQUEST_SURFACE


@dataclass(frozen=True, slots=True)
class FinishedTurn:
    """A turn that has its answer.

    Attributes:
        turn_id: The turn's id, which its events have too.
        message: What was sent to Hachi.
        answer: The answer.
        surface: Where the message was sent, such as ``cli`` or ``web``.
        model: The model that answered.
        tools: The tools it used, or None if unknown.
        changes: What the tools changed in the memory and in the calendar.
    """

    turn_id: str
    message: str
    answer: str
    surface: str
    model: str
    tools: Sequence[str] | None
    changes: MemoryChanges


def log_turn(
    turn: FinishedTurn,
    store: SessionStore,
    session_id: str,
    memory: MemoryManager,
    provider: MemoryProvider | None,
) -> int | None:
    """Save a turn's messages, and let the memory learn from what the user typed.

    A turn in which the user made Hachi forget something isn't learned from, because its
    message names what to forget. Neither is one that the model declined, and the facts that
    its tools added go too: each request that recalls them could be declined (BB-693).

    Args:
        turn: The turn.
        store: Where conversations are kept.
        session_id: The conversation.
        memory: The conversation's memory, which queues the search for facts.
        provider: The memory backend, if there is one.

    Returns:
        The row of the turn's message, or None if it wasn't stored.
    """
    if not is_kept(turn.surface):
        return None
    message_id = store.log_message(session_id, "user", turn.message)
    store.log_message(session_id, "assistant", turn.answer, model=turn.model or None)
    store.turns.names.name_newest(session_id, turn.turn_id)
    typed_id = store.turns.record_origin(session_id, surface=turn.surface, tools=turn.tools)
    is_declined = turn_outcome(turn.answer) is TurnOutcome.DECLINED
    if is_declined:
        store.turns.mark_declined(session_id)
        _forget_added(turn, provider)
    if typed_id is not None and turn.changes.has_forgotten:
        store.turns.forget(session_id, typed_id)
        return message_id
    if typed_id is None or is_declined:
        return message_id
    if provider is not None:
        for fact_id in turn.changes.saved:
            provider.add_fact_source(fact_id, FactSource(session_id, typed_id))
    memory.queue_fact_extraction(
        turn.message,
        session_id=session_id,
        message_id=typed_id,
        has_reminder=turn.changes.has_reminder,
    )
    return message_id


def note_unsaved(turn_surface: str, answer: str, error: Exception) -> str:
    """Return what to add to an *answer* that couldn't be saved with its question (BB-707).

    Without it, a person learns only after a restart that a part of the chat is missing.

    Args:
        turn_surface: Where the message was sent. Some surfaces keep nothing anyway.
        answer: The answer.
        error: Why it couldn't be saved.
    """
    if not is_kept(turn_surface) or not answer.strip():
        return ""
    # Another note at the end counts only in the last paragraph, so this one joins it.
    gap = "\n\n" if turn_outcome(answer) is TurnOutcome.FINISHED else "\n"
    return (
        f"{gap}[Hachi couldn't save this message and its answer: {error}. "
        "After a restart, they will be missing in this chat.]"
    )


def _forget_added(turn: FinishedTurn, provider: MemoryProvider | None) -> None:
    if provider is not None:
        for fact_id in turn.changes.added:
            provider.forget_fact(fact_id)
