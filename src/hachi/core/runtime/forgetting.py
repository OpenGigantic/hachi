"""Forget a fact or a whole conversation, everywhere Hachi keeps it.

What a person says ends up in several places: the message in ``sessions.db``, facts and a
digest in the memory files, their search index, and jobs that are waiting or done. Forgetting
starts with the messages and ends with the fact, so after a crash the fact is still there,
and forgetting it again finds the rest.

Copies that Hachi made earlier, such as a backup, and what a model provider or a chat app
received, are out of reach.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.memory import save_session_episode
from hachi.core.runtime.store import RunStateStore

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator
    from datetime import datetime

    from hachi.core.memory import FactSource, MemoryProvider
    from hachi.core.sessions import SessionStore, Turn
    from hachi.jobs.queue import JobQueue


@dataclass(frozen=True, slots=True)
class Stores:
    """Where Hachi keeps what a person said.

    Attributes:
        memory: The facts and digests.
        sessions: The conversations.
        jobs: The background jobs.
    """

    memory: MemoryProvider
    sessions: SessionStore
    jobs: JobQueue


@contextmanager
def open_stores(memory: MemoryProvider | None = None) -> Iterator[Stores]:
    """Open everything that forgetting changes, which also works while a gateway runs.

    Args:
        memory: The memory to use. Defaults to the one in the settings.
    """
    from hachi.core.config import load_effective_config
    from hachi.core.memory import open_memory
    from hachi.core.sessions import SessionStore
    from hachi.jobs.queue import SQLiteJobQueue

    sessions = SessionStore()
    jobs = SQLiteJobQueue(recover=False)
    try:
        yield Stores(memory or open_memory(load_effective_config().memory), sessions, jobs)
    finally:
        jobs.shutdown()
        sessions.shutdown()


@dataclass(frozen=True, slots=True)
class SourceMessage:
    """A message that taught Hachi a fact.

    Attributes:
        session_id: The conversation it is in.
        said_at: When the user typed it.
        text: The message.
    """

    session_id: str
    said_at: datetime
    text: str


@dataclass(frozen=True, slots=True)
class Forgotten:
    """What forgetting a fact changed.

    Attributes:
        messages: The messages it came from. Unless they were erased, they are still in
            their conversations, where nothing recalls them.
        is_erased: Whether their text was erased.
    """

    messages: tuple[SourceMessage, ...]
    is_erased: bool


def forget_fact(stores: Stores, fact_id: str, *, erase: bool = False) -> Forgotten | None:
    """Forget a fact, and stop using the messages that it came from.

    Args:
        stores: Where to look.
        fact_id: The fact's id in the memory index.
        erase: Also erase the text of those messages and of the answers to them.

    Returns:
        What changed, or None if there is no such fact.
    """
    sources = stores.memory.read_fact_sources(fact_id)
    if sources is None:
        return None
    messages = _find_messages(stores.sessions, sources)
    for source in sources:
        stores.sessions.turns.forget(source.session_id, source.message_id, erase=erase)
        stores.jobs.forget_session(source.session_id, source.message_id)
    for session_id in dict.fromkeys(source.session_id for source in sources):
        _renew_digest(stores, session_id)
    forgotten = stores.memory.forget_fact(fact_id)
    if forgotten is None:
        return None
    stores.sessions.turns.drop_recalled([*forgotten.texts, *(turn.text for turn in messages)])
    stores.sessions.turns.overwrite_deleted()
    return Forgotten(
        tuple(SourceMessage(turn.session_id, turn.said_at, turn.text) for turn in messages),
        is_erased=erase,
    )


def erase_forgotten(stores: Stores) -> int:
    """Erase the text of every message that Hachi forgot and that is still in a conversation.

    Args:
        stores: Where to look.

    Returns:
        How many messages of the user were erased. Their answers are erased with them.
    """
    turns = stores.sessions.turns
    kept = turns.read_forgotten()
    for turn in kept:
        turns.forget(turn.session_id, turn.id, erase=True)
    turns.drop_recalled([turn.text for turn in kept])
    turns.overwrite_deleted()
    return len(kept)


def find_sources(stores: Stores, fact_id: str) -> list[SourceMessage]:
    """Return the messages that a fact comes from, oldest first, or none if unknown."""
    turns = _find_messages(stores.sessions, stores.memory.read_fact_sources(fact_id) or ())
    return [SourceMessage(turn.session_id, turn.said_at, turn.text) for turn in turns]


def forget_conversations(
    stores: Stores, session_ids: Collection[str], *, with_facts: bool = False
) -> int:
    """Delete conversations and everything made from them, except the facts by default.

    Args:
        stores: Where to look.
        session_ids: The conversations, by their ids in the session store.
        with_facts: Also forget the facts that only these conversations taught.

    Returns:
        How many conversations were deleted.
    """
    stores.sessions.turns.drop_replies(session_ids)
    deleted = sum(stores.sessions.delete_session(session_id) for session_id in session_ids)
    _forget_leftovers(stores, session_ids, with_facts=with_facts)
    return deleted


def forget_taught_facts(stores: Stores, session_id: str) -> int:
    """Forget the facts that only one conversation taught, and return how many there were."""
    return stores.memory.forget_sessions([session_id], with_facts=True)


def forget_conversations_before(stores: Stores, cutoff_iso: str) -> int:
    """Delete the conversations that started before a time, but keep what they taught.

    Args:
        stores: Where to look.
        cutoff_iso: The time, in ISO 8601.

    Returns:
        How many conversations were deleted.
    """
    session_ids = stores.sessions.read_ids_before(cutoff_iso)
    stores.sessions.turns.drop_replies(session_ids)
    deleted = stores.sessions.delete_sessions_before(cutoff_iso)
    _forget_leftovers(stores, session_ids, with_facts=False)
    return deleted


def _forget_leftovers(stores: Stores, session_ids: Collection[str], *, with_facts: bool) -> None:
    """Delete the jobs, paused runs, digests, and delegated tasks of deleted conversations."""
    runs = RunStateStore()
    try:
        for session_id in session_ids:
            stores.jobs.forget_session(session_id)
            runs.delete_session(session_id)
    finally:
        runs.close()
    stores.memory.forget_sessions(session_ids, with_facts=with_facts)
    stores.sessions.turns.overwrite_deleted()


def _find_messages(sessions: SessionStore, sources: Iterable[FactSource]) -> list[Turn]:
    found = (sessions.turns.find(source.session_id, source.message_id) for source in sources)
    return sorted((turn for turn in found if turn is not None), key=lambda turn: turn.id)


def _renew_digest(stores: Stores, session_id: str) -> None:
    """Write a conversation's digest again from what may still be used, if it has one."""
    if not stores.memory.has_episode(session_id):
        return
    if not save_session_episode(stores.memory, stores.sessions, session_id):
        stores.memory.forget_sessions([session_id], with_facts=False)
