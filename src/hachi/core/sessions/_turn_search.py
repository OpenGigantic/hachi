"""Keyword search over what the user and the assistant said, in every session.

``sessions.db`` keeps an FTS5 index of the ``messages`` table. Triggers update it inside
the same transaction as the message, so a message is searchable once it is logged, and a
session deleted anywhere, in this process or another, leaves no words behind.
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.storage import FTS_TOKENIZER, match_any_word

if TYPE_CHECKING:
    import threading
    from collections.abc import Sequence

# A user's message starts the text of each attached file with this, the file's name, and "]".
ATTACHED_FILE = "[Attached file: "

# The index reads its text from the view, so tool output never reaches it.
_SCHEMA = (
    "CREATE VIEW turns AS SELECT id, content FROM messages WHERE role IN ('user', 'assistant')",
    "CREATE VIRTUAL TABLE turn_text USING fts5("
    f'content, content=turns, content_rowid=id, tokenize="{FTS_TOKENIZER}")',
    "CREATE TRIGGER turn_added AFTER INSERT ON messages"
    " WHEN new.role IN ('user', 'assistant') BEGIN"
    " INSERT INTO turn_text(rowid, content) VALUES (new.id, new.content); END",
    "CREATE TRIGGER turn_removed AFTER DELETE ON messages"
    " WHEN old.role IN ('user', 'assistant') BEGIN"
    " INSERT INTO turn_text(turn_text, rowid, content)"
    " VALUES ('delete', old.id, old.content); END",
    # The log repeats the session's text. Merging the index then drops the words that
    # belonged only to the deleted messages, which it otherwise keeps for a while.
    "CREATE TRIGGER session_removed AFTER DELETE ON sessions BEGIN"
    " DELETE FROM interaction_log WHERE session_id = old.id;"
    " INSERT INTO turn_text(turn_text) VALUES ('optimize'); END",
    "INSERT INTO turn_text(turn_text) VALUES ('rebuild')",
)

_SEARCH = (
    "SELECT m.id, m.session_id, m.role, m.content, m.timestamp,"
    " (SELECT json_group_array(json(e.tools)) FROM messages AS e"
    " WHERE e.session_id = m.session_id AND e.id <= m.id AND e.role = 'assistant'),"
    " EXISTS (SELECT 1 FROM messages AS e WHERE e.session_id = m.session_id AND e.id <= m.id"
    " AND e.role = 'user' AND instr(e.content, ?) > 0)"
    " FROM turn_text JOIN messages AS m ON m.id = turn_text.rowid"
    " WHERE turn_text MATCH ? ORDER BY turn_text.rank LIMIT ?"
)


@dataclass(frozen=True, slots=True)
class Turn:
    """One message of a conversation, found by a search.

    Attributes:
        id: The message's id, which is never reused.
        session_id: The session it belongs to.
        role: ``user`` or ``assistant``.
        text: The whole message.
        said_at: When it was logged.
        tools: The tools its session had used by then, in alphabetical order. Any answer can
            repeat what an earlier tool returned. None when an answer up to then comes from
            a version that didn't record its tools.
        after_file: Whether the user had attached a file by then, whose text an answer can repeat.
    """

    id: int
    session_id: str
    role: str
    text: str
    said_at: datetime.datetime
    tools: tuple[str, ...] | None
    after_file: bool


class TurnStore:
    """What the user and the assistant said in every session, searchable by its words."""

    def __init__(self, conn: sqlite3.Connection, lock: threading.Lock) -> None:
        """Use an open ``sessions.db``, and index its messages if that was never done.

        Args:
            conn: The session store's connection, with its tables created.
            lock: The lock that guards the connection.
        """
        self._conn = conn
        self._lock = lock
        conn.execute("PRAGMA secure_delete = ON")  # Overwrite deleted text on disk.
        if not self._is_indexed():
            self._create_index()

    def _is_indexed(self) -> bool:
        found = self._conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'turn_text'")
        return found.fetchone() is not None

    def _create_index(self) -> None:
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            if not self._is_indexed():  # Another process may have created it during the wait.
                columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
                if "tools" not in columns:
                    conn.execute("ALTER TABLE messages ADD COLUMN tools TEXT")
                for statement in _SCHEMA:
                    conn.execute(statement)
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
            raise

    def record_tools(self, session_id: str, tools: Sequence[str]) -> None:
        """Keep the names of the tools used for a session's newest answer.

        Args:
            session_id: The session.
            tools: The tools, or an empty list when the answer used none.
        """
        with self._lock:
            self._conn.execute(
                "UPDATE messages SET tools = ? WHERE id ="
                " (SELECT MAX(id) FROM messages WHERE session_id = ? AND role = 'assistant')",
                (json.dumps(list(tools)), session_id),
            )
            self._conn.commit()

    def search(self, query: str, limit: int) -> list[Turn]:
        """Find the messages that share the most, and the rarest, words with *query*.

        Args:
            query: The text to search for.
            limit: The most messages to return.

        Returns:
            The messages, best match first.
        """
        expression = match_any_word(query)
        if not expression:
            return []
        with self._lock:
            rows = self._conn.execute(_SEARCH, (ATTACHED_FILE, expression, limit)).fetchall()
        return [
            Turn(
                id=row[0],
                session_id=row[1],
                role=row[2],
                text=row[3],
                said_at=_read_time(row[4]),
                tools=_read_tools(row[5]),
                after_file=bool(row[6]),
            )
            for row in rows
        ]


def _read_time(stored: str) -> datetime.datetime:
    moment = datetime.datetime.fromisoformat(stored)
    return moment if moment.tzinfo else moment.replace(tzinfo=datetime.UTC)


def _read_tools(stored: str) -> tuple[str, ...] | None:
    """Combine the tool lists of a session's answers; None when one of them is unknown."""
    answers: list[list[str] | None] = json.loads(stored)
    known = [tools for tools in answers if tools is not None]
    if len(known) < len(answers):
        return None
    return tuple(sorted({tool for tools in known for tool in tools}))
