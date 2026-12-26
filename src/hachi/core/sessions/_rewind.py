"""SessionStore queries that cut a session's transcript back to just before one turn."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Sequence

    from hachi.core.sessions._open import ConnectionLock

_TURNS_FROM = """
SELECT turn_id, id FROM messages JOIN message_turns USING (id)
WHERE session_id = :session AND role = 'user' AND id >= (
    SELECT min(id) FROM messages JOIN message_turns USING (id)
    WHERE session_id = :session AND role = 'user' AND turn_id = :turn)
ORDER BY id
"""


class TranscriptRewindMixin:
    """Gives SessionStore the queries a conversation rewind needs."""

    _conn: sqlite3.Connection
    _lock: ConnectionLock

    if TYPE_CHECKING:

        def _flush_locked(self) -> None: ...

    def messages_before(
        self, session_id: str, message_id: int, limit: int
    ) -> list[tuple[str, str]]:
        """Return the newest transcript messages of a session older than one row.

        Args:
            session_id: The session.
            message_id: The row id to stop before.
            limit: The most messages to return.

        Returns:
            ``(role, content)`` pairs, oldest first.
        """
        with self._lock:
            self._flush_locked()
            rows = self._conn.execute(
                "SELECT role, content FROM messages WHERE session_id = ? AND id < ? "
                "ORDER BY id DESC LIMIT ?",
                (session_id, message_id, limit),
            ).fetchall()
        return [(str(role), str(content or "")) for role, content in reversed(rows)]

    def read_turns_from(self, session_id: str, turn_id: str) -> list[tuple[str, int]]:
        """Return a turn of a session and every later one, oldest first.

        Args:
            session_id: The session.
            turn_id: The first turn to return.

        Returns:
            Each turn's id and the row id of its user message, or nothing if the transcript
            doesn't have that turn. Turns of versions that didn't save the id are left out.
        """
        with self._lock:
            self._flush_locked()
            rows = self._conn.execute(_TURNS_FROM, {"session": session_id, "turn": turn_id})
            return [(str(turn), int(row_id)) for turn, row_id in rows]

    def was_rewound(self, session_id: str, turn_id: str) -> bool:
        """Return whether a rewind removed a turn from a session."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM interaction_log"
                " WHERE session_id = ? AND turn_id = ? AND rewound_at IS NOT NULL",
                (session_id, turn_id),
            ).fetchone()
        return row is not None

    def rewind_transcript(
        self,
        session_id: str,
        *,
        first_message_id: int,
        turn_ids: Sequence[str],
        rewound_at: str,
    ) -> int:
        """Delete a session's transcript from one row on, and mark those turns rewound.

        Rows logged earlier but not yet committed are committed first, so they stay.
        The delete and the marking happen in one transaction.

        Args:
            session_id: The session.
            first_message_id: The row id of the first turn's user message.
            turn_ids: The ids of the turns being removed, whose ``interaction_log`` rows
                get ``rewound_at`` and stay as the audit trail.
            rewound_at: The ISO 8601 time to record.

        Returns:
            How many transcript rows the session has left.
        """
        with self._lock:
            self._flush_locked()
            with self._conn:
                self._conn.execute(
                    "DELETE FROM messages WHERE session_id = ? AND id >= ?",
                    (session_id, first_message_id),
                )
                self._conn.executemany(
                    "UPDATE interaction_log SET rewound_at = ? "
                    "WHERE session_id = ? AND turn_id = ? AND rewound_at IS NULL",
                    [(rewound_at, session_id, turn_id) for turn_id in turn_ids],
                )
            (remaining,) = self._conn.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id = ?", (session_id,)
            ).fetchone()
        return int(remaining)
