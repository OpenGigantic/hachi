"""The part of the message search for text without spaces between words (BB-401).

``turn_text`` takes a whole sentence of Chinese, Japanese, or Thai for one word. This second
FTS5 table, ``turn_pieces``, holds the words with such text, split into short pieces, and has
no row for other messages. SQLite can't split them itself, so ``SessionStore`` adds the row in
the transaction that logs the message. Triggers remove it, which works in every process.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.storage import FTS_TOKENIZER, split_unspaced_words

if TYPE_CHECKING:
    import sqlite3

_SCHEMA = (
    f'CREATE VIRTUAL TABLE turn_pieces USING fts5(pieces, tokenize="{FTS_TOKENIZER}")',
    "CREATE TRIGGER pieces_removed AFTER DELETE ON messages BEGIN"
    " DELETE FROM turn_pieces WHERE rowid = old.id; END",
    # Merging the index drops the words of deleted messages, as for ``turn_text``.
    "CREATE TRIGGER session_pieces_removed AFTER DELETE ON sessions BEGIN"
    " INSERT INTO turn_pieces(turn_pieces) VALUES ('optimize'); END",
)


def create_pieces(conn: sqlite3.Connection) -> None:
    """Create the table and fill it from the messages that are already logged.

    Args:
        conn: An open ``sessions.db`` with the view ``turns``, inside a transaction.
    """
    for statement in _SCHEMA:
        conn.execute(statement)
    for message_id, text in conn.execute("SELECT id, content FROM turns"):
        add_pieces(conn, message_id, text or "")


def add_pieces(conn: sqlite3.Connection, message_id: int, text: str) -> None:
    """Make one message searchable by the parts of its text without spaces.

    Args:
        conn: An open ``sessions.db``. The caller commits.
        message_id: The message, which has no row yet.
        text: What it says.
    """
    pieces = split_unspaced_words(text)
    if pieces:
        conn.execute("INSERT INTO turn_pieces(rowid, pieces) VALUES (?, ?)", (message_id, pieces))
