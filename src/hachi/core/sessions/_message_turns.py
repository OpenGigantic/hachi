"""Which turn each saved message belongs to."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterable, Mapping, Sequence

    from hachi.core.sessions._open import ConnectionLock

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS message_turns (id INTEGER PRIMARY KEY, turn_id TEXT NOT NULL)",
    "CREATE TRIGGER IF NOT EXISTS message_turns_drop AFTER DELETE ON messages BEGIN"
    " DELETE FROM message_turns WHERE id = old.id; END",
)
_READ = """
SELECT role, content, tool_name, timestamp, model, turn_id
FROM messages LEFT JOIN message_turns USING (id)
WHERE id IN (SELECT id FROM messages WHERE session_id = ?1 ORDER BY id DESC LIMIT ?2)
    OR id IN (SELECT id FROM messages WHERE session_id = ?1 ORDER BY id LIMIT ?3)
ORDER BY id
"""


class MessageTurns:
    """The turns of saved messages. Those saved by older versions have none."""

    def __init__(self, conn: sqlite3.Connection, lock: ConnectionLock) -> None:
        """Create the table if there is none.

        Args:
            conn: The session store's connection.
            lock: The lock that guards it.
        """
        self._conn = conn
        self._lock = lock
        with lock:
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.commit()

    def read_messages(self, session_id: str, limit: int, opening: int) -> list[dict[str, Any]]:
        """Return a session's newest messages, oldest first, each with its turn and its tools.

        Args:
            session_id: The session.
            limit: The most messages to return.
            opening: How many of its oldest messages to return before them.
        """
        with self._lock:
            rows = self._conn.execute(_READ, (session_id, limit, opening)).fetchall()
        return self.with_tools(session_id, rows)

    def read_turns(self, session_id: str, turn_ids: Sequence[str]) -> list[dict[str, Any]]:
        """Return the messages of some turns of a session, oldest first.

        Args:
            session_id: The session.
            turn_ids: The turns.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT role, content FROM messages JOIN message_turns USING (id)"
                " WHERE session_id = ? AND turn_id IN (SELECT value FROM json_each(?))"
                " ORDER BY id",
                (session_id, json.dumps(list(turn_ids))),
            ).fetchall()
        return [dict(row) for row in rows]

    def with_tools(
        self, session_id: str, messages: Iterable[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        """Return *messages* with ``tools``, the names of the tools that each answer used."""
        with self._lock:
            turns = self._conn.execute(
                "SELECT turn_id, tool_calls FROM interaction_log"
                " WHERE session_id = ? AND turn_id IS NOT NULL AND tool_calls IS NOT NULL",
                (session_id,),
            ).fetchall()
        tools = {("assistant", turn_id): json.loads(names) for turn_id, names in turns}
        return [
            {**message, "tools": tools.get((message["role"], message["turn_id"]), [])}
            for message in messages
        ]

    def name_newest(self, session_id: str, turn_id: str) -> None:
        """Note the turn of a session's newest message and answer."""
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO message_turns SELECT max(id), ? FROM messages"
                " WHERE session_id = ? AND role IN ('user', 'assistant') GROUP BY role",
                (turn_id, session_id),
            )
            self._conn.commit()
