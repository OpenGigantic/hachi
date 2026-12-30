"""Messages that the model declined to answer, so no later request holds them (BB-650).

A message stays in its conversation, where the user sees it. Claude declines every request
that contains it, so nothing recalls it or learns from it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3

CREATE_TABLE = (
    "CREATE TABLE IF NOT EXISTS declined_messages (message_id INTEGER PRIMARY KEY) WITHOUT ROWID"
)
# The session's newest message of the user, and the reply to it.
_MARK_NEWEST = """
INSERT OR IGNORE INTO declined_messages SELECT id FROM messages
WHERE session_id = ?1 AND id >=
    (SELECT max(id) FROM messages WHERE session_id = ?1 AND role = 'user')
"""


def mark_newest(conn: sqlite3.Connection, session_id: str) -> None:
    """Mark a session's newest message and the reply to it, in the open transaction."""
    conn.execute(_MARK_NEWEST, (session_id,))
