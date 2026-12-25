"""Forget a fact or a whole conversation, everywhere Hachi keeps it.

What a person says ends up in several places: the message in ``sessions.db``, facts and a
digest in the memory files, their search index, and jobs that are waiting or done. Forgetting
starts with the messages and ends with the fact, so after a crash the fact is still there,
and forgetting it again finds the rest.

Copies that Hachi made earlier, such as a backup, and what a model provider or a chat app
received, are out of reach.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.memory import (
    FactHistory,
    FactSource,
    build_episode_summary,
    save_session_episode,
)
from hachi.core.runtime.store import RunStateStore
from hachi.core.storage import find_words, holds_most, read_words

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
    from datetime import datetime

    from hachi.core.memory import MemoryProvider
    from hachi.core.sessions import SessionStore, Turn
    from hachi.jobs.queue import JobQueue

# In a fact, which is about the user now. The "s" is that of "user's".
_SAY_NOTHING = frozenset({"user", "s", "now", "currently"})
_IS = re.compile(r"\b(?:is|are|was|were)\b", re.IGNORECASE)
_MOST_SAME = 10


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
        text: What the fact said.
        messages: The messages it came from.
        repeats: Other messages that say the same, or whose answers do.
        kept: How many of all those still have their text. Nothing recalls them, but the
            user can read them in their conversations.
        copies: Other facts from these messages that said the same, which are gone too.
        left: The other facts that only these messages taught, by their ids.
        similar: The ids of those that have a word of the forgotten one, also in another form.
        same: Facts that say the same but come from other messages, by their ids. They stay,
            because only the user knows whether they mean the same.
    """

    text: str
    messages: tuple[SourceMessage, ...]
    repeats: tuple[SourceMessage, ...]
    kept: int
    copies: tuple[str, ...]
    left: Mapping[str, str]
    similar: frozenset[str]
    same: Mapping[str, str]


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
    learned = _forget_notes(stores, messages) if erase else []
    _take_back(stores, [*messages, *repeats], erased=taught if erase else ())
    others = _find_others(stores, fact_id, [*messages, *repeats])
    copies = [other_id for other_id, other in others.items() if _is_copy(other, fact)]
    copied = [text for other_id in copies for text in others[other_id].texts]
    for each in [*copies, fact_id]:
        stores.memory.forget_fact(each)  # Another call can have removed a copy meanwhile.
    turns.drop_recalled([*fact.texts, *copied, *learned, *_with_digests(stores, messages)])
    turns.overwrite_deleted()
    left = {name: other.texts[0] for name, other in others.items() if name not in copies}
    return Forgotten(
        text=fact.texts[0],
        messages=_as_sources(messages),
        repeats=_as_sources(repeats),
        kept=len(repeats) + (0 if erase else len(messages)),
        copies=tuple(others[other_id].texts[0] for other_id in copies),
        left=left,
        similar=frozenset(name for name, text in left.items() if _shares_a_word(text, fact)),
        same=_find_same(stores, fact),
    )


def is_about(text: str, words: str) -> bool:
    """Return whether a text has most of the words that somebody looks for."""
    return holds_most(text, _read_content(words))


def find_messages_about(stores: Stores, words: str) -> list[Turn]:
    """Return the past messages that have most of some words, or whose answers do, newest first."""
    return stores.sessions.turns.find_mentions(_read_content(words))


def forget_message(stores: Stores, message_id: int) -> Forgotten | None:
    """Stop using a message of the user and the answer to it.

    Args:
        stores: Where to look.
        message_id: The message's id in the session store.

    Returns:
        What changed, or None if no message that is still used has this id.
    """
    message = stores.sessions.turns.find_message(message_id)
    if message is None or message.is_forgotten:
        return None
    _take_back(stores, [message])
    stores.sessions.turns.drop_recalled(_with_digests(stores, [message]))
    stores.sessions.turns.overwrite_deleted()
    others = _find_others(stores, "", [message])
    left = {name: other.texts[0] for name, other in others.items()}
    wanted = FactHistory(texts=(message.text,), sources=())
    return Forgotten(
        text=message.text,
        messages=_as_sources([message]),
        repeats=(),
        kept=1,
        copies=(),
        left=left,
        similar=frozenset(name for name, text in left.items() if _shares_a_word(text, wanted)),
        same={},
    )


def _take_back(stores: Stores, said: Collection[Turn], *, erased: Collection[int] = ()) -> None:
    """Stop using some messages, and erase the text of those whose ids are in *erased*."""
    for turn in said:
        stores.sessions.turns.forget(turn.session_id, turn.id, erase=turn.id in erased)
        stores.jobs.forget_session(turn.session_id, turn.id)
    for session_id in dict.fromkeys(turn.session_id for turn in said):
        _renew_digest(stores, session_id)


def _find_others(stores: Stores, fact_id: str, said: Collection[Turn]) -> dict[str, FactHistory]:
    """Return the other facts that only some messages taught, by their ids."""
    sources = {FactSource(turn.session_id, turn.id) for turn in said}
    others = {}
    for other_id in stores.memory.read_facts_of({turn.session_id for turn in said}):
        other = stores.memory.read_fact(other_id)
        if fact_id in (other_id, other_id.rpartition(":")[2]) or other is None:
            continue
        if other.sources and sources.issuperset(other.sources):
            others[other_id] = other
    return others


def _find_same(stores: Stores, fact: FactHistory) -> dict[str, str]:
    """Return the facts in the memory files that say the same as one that is gone."""
    found = {}
    for result in stores.memory.search(fact.texts[0], top_k=_MOST_SAME):
        other = stores.memory.read_fact(result["id"])
        if other is not None and _is_copy(other, fact):
            found[result["id"]] = other.texts[0]
    return found


def _shares_a_word(text: str, fact: FactHistory) -> bool:
    """Return whether two facts have a word in common, such as "allergic" and "allergy"."""
    said = fact.texts[0]
    return bool(find_words(said, _read_content(text)) or find_words(text, _read_content(said)))


def _read_content(text: str) -> list[str]:
    return [word for word in read_words(text) if word not in _SAY_NOTHING]


def _is_copy(other: FactHistory, fact: FactHistory) -> bool:
    """Return whether two facts say the same in the same words.

    A tool and the search for facts can both save what a message says. If their words differ,
    only the user knows whether the other fact should go too (BB-848). Their order counts, as in
    "from Rome to Paris", but "Dr. Rao is the dentist" is "The dentist is Dr. Rao".
    """
    said, others = _read_sides(fact.texts[0]), _read_sides(other.texts[0])
    return any(said) and said in (others, others[::-1])


def _read_sides(text: str) -> tuple[list[str], ...]:
    """Return the words before the first "is" of a fact, and those behind it."""
    sides = _IS.split(text, maxsplit=1)
    return tuple(_read_content(side) for side in sides)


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
    learned = _forget_notes(stores, kept)
    for turn in kept:
        turns.forget(turn.session_id, turn.id, erase=True)
        stores.jobs.forget_session(turn.session_id, turn.id)
    turns.drop_recalled([*learned, *_with_digests(stores, kept)])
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
    taught = stores.memory.read_facts_of([session_id], with_ended=True)
    forgotten = stores.memory.forget_sessions([session_id], with_facts=True)
    stores.sessions.turns.drop_recalled(list(taught.values()))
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


def _forget_notes(stores: Stores, messages: Iterable[Turn]) -> list[str]:
    """Remove what other stores noted in the turns of messages whose text is to be erased.

    It comes before the text goes, so after a crash the same request finds the rest.

    Returns:
        What the facts said that Hachi learned from the answers of sub-agents.
    """
    spans = [stores.sessions.turns.read_span(message) for message in messages]
    runs = RunStateStore()
    try:
        for span in spans:
            runs.forget_reason(span)
    finally:
        runs.close()
    return [text for span in spans for text in stores.memory.forget_delegations(span)]


def _forget_recalled(stores: Stores, session_ids: Collection[str], *, with_facts: bool) -> None:
    """Take what other conversations recalled from these out of the log, before their end."""
    texts = _find_digests(stores, lambda: stores.sessions.turns.read_openings(session_ids))
    if with_facts:
        texts += stores.memory.read_facts_of(session_ids, with_ended=True).values()
    stores.sessions.turns.drop_recalled(texts)


def _with_digests(stores: Stores, messages: Collection[Turn]) -> list[str]:
    """Return the texts of messages, and the logged digests that repeat one of them."""
    texts = [message.text for message in messages]
    return [*texts, *_find_digests(stores, lambda: texts)]


def _find_digests(stores: Stores, read_texts: Callable[[], Iterable[str]]) -> list[str]:
    """Return the logged digests that repeat a message, which has to begin like the original."""
    logged = stores.sessions.turns.read_logged_digests()
    if not logged:
        return []
    digests = [build_episode_summary([{"user_input": text}]) for text in read_texts()]
    said = {message for digest in digests for message in _read_messages(digest)}
    return [digest for digest in logged if not said.isdisjoint(_read_messages(digest))]


def _read_messages(digest: str) -> list[str]:
    """Return the messages of the user in a digest, each as short as it is there."""
    return [turn.partition("\n  Agent: ")[0] for turn in digest.split("\n- User: ")[1:]]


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
