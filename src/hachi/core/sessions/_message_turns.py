"""Which turn each saved message belongs to."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3
    import threading

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS message_turns (id INTEGER PRIMARY KEY, turn_id TEXT NOT NULL)",
    "CREATE TRIGGER IF NOT EXISTS message_turns_drop AFTER DELETE ON messages BEGIN"
    " DELETE FROM message_turns WHERE id = old.id; END",
)


class MessageTurns:
    """The turns of saved messages. Those saved by older versions have none."""

    def __init__(self, conn: sqlite3.Connection, lock: threading.Lock) -> None:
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

    def name_newest(self, session_id: str, turn_id: str) -> None:
        """Note the turn of a session's newest message and answer."""
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO message_turns SELECT max(id), ? FROM messages"
                " WHERE session_id = ? AND role IN ('user', 'assistant') GROUP BY role",
                (turn_id, session_id),
            )
            self._conn.commit()
