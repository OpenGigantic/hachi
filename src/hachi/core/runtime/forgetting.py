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

from hachi.core.memory import build_episode_summary, save_session_episode
from hachi.core.runtime.store import RunStateStore

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator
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
        messages: The messages it came from.
        repeats: Other messages that say the same, or whose answers do.
        kept: How many of all those still have their text. Nothing recalls them, but the
            user can read them in their conversations.
    """

    messages: tuple[SourceMessage, ...]
    repeats: tuple[SourceMessage, ...]
    kept: int


def forget_fact(stores: Stores, fact_id: str, *, erase: bool = False) -> Forgotten | None:
    """Forget a fact, and stop using the messages that it came from.

    Args:
        stores: Where to look.
        fact_id: The fact's id in the memory index.
        erase: Also erase the text of those messages and of the answers to them. Messages
            that only repeat the fact keep their text, because a rule finds them, which
            can be wrong.

    Returns:
        What changed, or None if there is no such fact.
    """
    fact = stores.memory.read_fact(fact_id)
    if fact is None:
        return None
    turns = stores.sessions.turns
    messages = _find_messages(stores.sessions, fact.sources)
    taught = {turn.id for turn in messages}
    found = {turn.id: turn for text in fact.texts for turn in turns.find_repeats(text)}
    repeats = [found[message_id] for message_id in sorted(found.keys() - taught)]
    for turn in [*messages, *repeats]:
        turns.forget(turn.session_id, turn.id, erase=erase and turn.id in taught)
        stores.jobs.forget_session(turn.session_id, turn.id)
    for session_id in dict.fromkeys(turn.session_id for turn in [*messages, *repeats]):
        _renew_digest(stores, session_id)
    if stores.memory.forget_fact(fact_id) is None:
        return None
    turns.drop_recalled([*fact.texts, *(turn.text for turn in messages)])
    turns.overwrite_deleted()
    kept = len(repeats) + (0 if erase else len(messages))
    return Forgotten(_as_sources(messages), _as_sources(repeats), kept)


def read_forgotten(stores: Stores) -> list[SourceMessage]:
    """Return the messages that nothing recalls but that still have their text, oldest first."""
    return list(_as_sources(stores.sessions.turns.read_forgotten()))


def erase_forgotten(stores: Stores, may_erase_in: Callable[[str], bool] | None = None) -> int:
    """Erase the text of the messages that nothing recalls any more, and of their answers.

    Args:
        stores: Where to look.
        may_erase_in: Says whether to erase in a conversation, by its id. Defaults to all.

    Returns:
        How many messages of the user were erased.
    """
    turns = stores.sessions.turns
    kept = [
        turn
        for turn in turns.read_forgotten()
        if may_erase_in is None or may_erase_in(turn.session_id)
    ]
    for turn in kept:
        turns.forget(turn.session_id, turn.id, erase=True)
        stores.jobs.forget_session(turn.session_id, turn.id)
    turns.drop_recalled([turn.text for turn in kept])
    turns.overwrite_deleted()
    return len(kept)


def find_sources(stores: Stores, fact_id: str) -> list[SourceMessage]:
    """Return the messages that a fact comes from, oldest first, or none if unknown."""
    fact = stores.memory.read_fact(fact_id)
    return list(_as_sources(_find_messages(stores.sessions, fact.sources if fact else ())))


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
    _forget_recalled(stores, session_ids, with_facts=with_facts)
    stores.sessions.turns.drop_replies(session_ids)
    deleted = sum(stores.sessions.delete_session(session_id) for session_id in session_ids)
    _forget_leftovers(stores, session_ids, with_facts=with_facts)
    return deleted


def forget_taught_facts(stores: Stores, session_id: str) -> int:
    """Forget the facts that only one conversation taught, and return how many there were."""
    texts = _read_taught_facts(stores, session_id)
    forgotten = stores.memory.forget_sessions([session_id], with_facts=True)
    stores.sessions.turns.drop_recalled(texts)
    stores.sessions.turns.overwrite_deleted()
    return forgotten


def forget_conversations_before(stores: Stores, cutoff_iso: str) -> int:
    """Delete the conversations that started before a time, but keep what they taught.

    Args:
        stores: Where to look.
        cutoff_iso: The time, in ISO 8601.

    Returns:
        How many conversations were deleted.
    """
    session_ids = stores.sessions.links.find_started_before(cutoff_iso)
    _forget_recalled(stores, session_ids, with_facts=False)
    stores.sessions.turns.drop_replies(session_ids)
    deleted = stores.sessions.delete_sessions_before(cutoff_iso)
    _forget_leftovers(stores, session_ids, with_facts=False)
    return deleted


def _forget_recalled(stores: Stores, session_ids: Collection[str], *, with_facts: bool) -> None:
    """Take what other conversations recalled from these out of the log, before their end."""
    turns = stores.sessions.turns
    texts = []
    if digests := turns.read_logged_digests():
        said = [line for session_id in session_ids for line in _digest_lines(stores, session_id)]
        texts = [digest for digest in digests if any(line in digest for line in said)]
    if with_facts:
        texts += [text for one in session_ids for text in _read_taught_facts(stores, one)]
    turns.drop_recalled(texts)


def _digest_lines(stores: Stores, session_id: str) -> list[str]:
    """Return how the digest of a conversation repeats each message of the user."""
    said = {row["user_input"] for row in stores.sessions.get_interactions(session_id, limit=-1)}
    digests = [build_episode_summary([{"user_input": text}]) for text in said if text]
    return [digest.partition("\n")[2] for digest in digests]


def _read_taught_facts(stores: Stores, session_id: str) -> list[str]:
    """Return the texts of the facts that only one conversation taught, with older versions."""
    facts = stores.memory.read_facts_of(session_id, with_ended=True)
    histories = [stores.memory.read_fact(fact_id) for fact_id in facts]
    older = [text for history in histories if history for text in history.texts]
    return list(dict.fromkeys([*facts.values(), *older]))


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


def _as_sources(turns: Iterable[Turn]) -> tuple[SourceMessage, ...]:
    return tuple(SourceMessage(turn.session_id, turn.said_at, turn.text) for turn in turns)


def _find_messages(sessions: SessionStore, sources: Iterable[FactSource]) -> list[Turn]:
    found = (sessions.turns.find(source.session_id, source.message_id) for source in sources)
    return sorted((turn for turn in found if turn is not None), key=lambda turn: turn.id)


def _renew_digest(stores: Stores, session_id: str) -> None:
    """Write a conversation's digest again from what may still be used, if it has one."""
    if not stores.memory.has_episode(session_id):
        return
    if not save_session_episode(stores.memory, stores.sessions, session_id):
        stores.memory.forget_sessions([session_id], with_facts=False)
