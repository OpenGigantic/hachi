"""Find the past messages that say what a fact says, in other words.

A person who makes Hachi forget something doesn't want it back because an answer in a later
conversation repeated it. A turn that an edit removed counts too, as the interaction log keeps
it. In such a turn the answer has the id of the user's message, negated.

A turn repeats a fact when the question and the answer together hold most of the fact's rare
words, or all of its names and numbers and some of the rest. Turns with fewer of the words are
only possible repeats, which somebody has to judge.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.sessions import _edited_messages, _forgotten
from hachi.core.storage import (
    find_excerpt,
    find_words,
    holds_most,
    match_any_word,
    read_names,
    read_words,
)

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterator, Sequence

# Shares of the weight of a fact's words. For 100 facts and 500 turns that say one of them in
# other words, these find 84% in a new installation and 67% among hundreds of turns. Of 500
# turns on the same subjects that don't say it, they take 5% (BB-915).
_LEAST_SHARE = 0.6
_LEAST_WITH_NAMES = 0.3
_LEAST_WITH_ONE_NAME = 0.4
_LEAST_POSSIBLE = 0.25
_PASSAGE = 300  # A long answer holds many words that have nothing to do with each other.
_MOST_READ = 50
_IGNORED = {"user", "s"}  # What a fact calls the person, who never says it: "User's".

# Text without spaces is in a table of its own.
_BEST_MATCHES = """
SELECT m.id, m.session_id, m.content
FROM (
    SELECT * FROM (SELECT rowid AS id FROM turn_text
        WHERE turn_text MATCH ?1 ORDER BY rank LIMIT ?2)
    UNION
    SELECT * FROM (SELECT rowid AS id FROM turn_pieces
        WHERE turn_pieces MATCH ?1 ORDER BY rank LIMIT ?2)
) AS hit JOIN messages AS m ON m.id = hit.id
"""
_COUNT_HOLDING = """
SELECT count(*) FROM (
    SELECT rowid FROM turn_text WHERE turn_text MATCH ?1
    UNION SELECT rowid FROM turn_pieces WHERE turn_pieces MATCH ?1
)
"""
_ASKED_BY = "SELECT max(id) FROM messages WHERE session_id = ? AND role = 'user' AND id <= ?"


@dataclass(frozen=True, slots=True)
class Repeat:
    """A turn with words of a fact.

    Attributes:
        session_id: The conversation it is in.
        asked: The user's message.
        having: The messages of the turn that have the words: the user's, the answer, or both.
        share: How much of the weight of the fact's words they have together, from 0 to 1.
        is_sure: Whether the turn counts as saying the fact.
    """

    session_id: str
    asked: int
    having: tuple[int, ...]
    share: float
    is_sure: bool


def find_repeats(conn: sqlite3.Connection, fact: str) -> list[Repeat]:
    """Find the turns that say what a fact says, or that may, the likeliest first.

    Args:
        conn: The connection to ``sessions.db``.
        fact: The fact's text.
    """
    removed = _edited_messages.read_removed(conn, _forgotten.ERASED)
    weights = _weigh_words(conn, fact, [text for turn in removed for text in turn[2:] if text])
    total = sum(weights.values())
    if not total:
        return []
    names = read_names(fact)
    turns: dict[tuple[str, int], dict[int, str]] = {}
    passages_found = [*_read_passages(conn, fact), *_read_removed_passages(removed, fact)]
    for session_id, asked, message_id, passage in passages_found:
        turns.setdefault((session_id, asked), {})[message_id] = passage
    found = []
    for (session_id, asked), passages in turns.items():
        # A question and the answer to it say one thing: "Their number?" "555-0142".
        said = "\n".join(passages.values())
        share = sum(weights[word] for word in find_words(said, weights)) / total
        is_sure = _says_enough(share, len(find_words(said, names)), len(names))
        if is_sure or share >= _LEAST_POSSIBLE:
            found.append(Repeat(session_id, asked, tuple(sorted(passages)), share, is_sure))
    return sorted(found, key=lambda repeat: (-repeat.share, repeat.asked))


def _says_enough(share: float, held: int, names: int) -> bool:
    """Return whether a turn says a fact, by its words and by how many of the names it has."""
    if names and held == names:
        return share >= (_LEAST_WITH_NAMES if names > 1 else _LEAST_WITH_ONE_NAME)
    return share >= _LEAST_SHARE and 2 * held >= names


def find_mentions(conn: sqlite3.Connection, words: Sequence[str]) -> set[int]:
    """Find the turns that have most of the words that somebody looks for.

    Args:
        conn: The connection to ``sessions.db``.
        words: Lowercase words, as :func:`~hachi.core.storage.read_words` returns them.

    Returns:
        The user's message of each turn, whether the message or the answer to it has them.
    """
    return {
        asked
        for _, asked, _, passage in _read_passages(conn, " ".join(words))
        if holds_most(passage, words)
    }


def _read_passages(conn: sqlite3.Connection, query: str) -> Iterator[tuple[str, int, int, str]]:
    """Yield the best matches: session, user's message, message, and the passage that fits."""
    expression = match_any_word(query)
    if not expression:
        return
    for message_id, session_id, text in conn.execute(
        _BEST_MATCHES, (expression, _MOST_READ)
    ).fetchall():
        asked = conn.execute(_ASKED_BY, (session_id, message_id)).fetchone()[0]
        if asked is not None:
            yield session_id, asked, message_id, find_excerpt(text, query, _PASSAGE)


def _read_removed_passages(
    removed: Sequence[tuple[str, int, str, str]], fact: str
) -> Iterator[tuple[str, int, int, str]]:
    """Yield, like :func:`_read_passages`, what removed turns have of the fact's words."""
    words = [word for word in read_words(fact) if word not in _IGNORED]
    for session_id, asked, question, answer in removed:
        for message_id, text in ((asked, question), (-asked, answer)):
            if find_words(text, words):
                yield session_id, asked, message_id, find_excerpt(text, fact, _PASSAGE)


def _weigh_words(conn: sqlite3.Connection, fact: str, removed: Sequence[str]) -> dict[str, float]:
    """Return how rare each word of a fact is in past messages, without those in none.

    *removed* holds the messages that edits took out of their conversations.
    """
    messages = conn.execute("SELECT count(*) FROM turn_origin").fetchone()[0] + len(removed)
    weights = {}
    for word in read_words(fact):
        holding = conn.execute(_COUNT_HOLDING, (match_any_word(word),)).fetchone()[0]
        holding += sum(1 for text in removed if find_words(text, [word]))
        if holding and word not in _IGNORED:
            weights[word] = max(0.0, math.log((messages + 1) / (holding + 0.5)))
    return weights
