"""Find the past messages that say what a fact says, in other words.

A person who makes Hachi forget something doesn't want it back because an answer in a later
conversation repeated it. A message repeats a fact when one passage of it holds most of the
fact's rare words.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from hachi.core.storage import (
    find_excerpt,
    find_words,
    holds_most,
    match_any_word,
    read_words,
)

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterator, Sequence

# On 56 people's memories from a public benchmark, 16 of the 18 messages that this finds in
# other conversations say the same as the fact.
_LEAST_SHARE = 0.6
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


def find_repeats(conn: sqlite3.Connection, fact: str) -> set[tuple[str, int]]:
    """Find the turns that say what a fact says.

    Args:
        conn: The connection to ``sessions.db``.
        fact: The fact's text.

    Returns:
        The session and the user's message of each turn, whether the message or the answer
        to it repeats the fact.
    """
    weights = _weigh_words(conn, fact)
    total = sum(weights.values())
    if not total:
        return set()
    return {
        (session_id, asked)
        for session_id, asked, passage in _read_passages(conn, fact)
        if sum(weights[word] for word in find_words(passage, weights)) >= _LEAST_SHARE * total
    }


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
        for _, asked, passage in _read_passages(conn, " ".join(words))
        if holds_most(passage, words)
    }


def _read_passages(conn: sqlite3.Connection, query: str) -> Iterator[tuple[str, int, str]]:
    """Yield the best matches: the session, the user's message, and the passage that fits."""
    expression = match_any_word(query)
    if not expression:
        return
    for message_id, session_id, text in conn.execute(
        _BEST_MATCHES, (expression, _MOST_READ)
    ).fetchall():
        asked = conn.execute(_ASKED_BY, (session_id, message_id)).fetchone()[0]
        if asked is not None:
            yield session_id, asked, find_excerpt(text, query, _PASSAGE)


def _weigh_words(conn: sqlite3.Connection, fact: str) -> dict[str, float]:
    """Return how rare each word of a fact is in past messages, without those in none."""
    messages = conn.execute("SELECT count(*) FROM turn_origin").fetchone()[0]
    weights = {}
    for word in read_words(fact):
        holding = conn.execute(_COUNT_HOLDING, (match_any_word(word),)).fetchone()[0]
        if holding and word not in _IGNORED:
            weights[word] = max(0.0, math.log((messages + 1) / (holding + 0.5)))
    return weights
