"""Messages that an edit removed from their conversation, as the interaction log keeps them.

A rewind deletes a message from the transcript and keeps the turn's row in ``interaction_log``.
It notes the message's id on that row, so forgetting a fact still finds the text that taught it.
Rows that an older version rewound have no id, and nothing here guesses which message they held.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3

# Run before the transcript rows go, because their turns go with them.
NOTE_MESSAGE_IDS = """
UPDATE interaction_log SET message_id = (
    SELECT m.id FROM messages AS m JOIN message_turns AS t USING (id)
    WHERE m.session_id = :session AND m.role = 'user' AND t.turn_id = interaction_log.turn_id)
WHERE session_id = :session AND turn_id IN (
    SELECT t.turn_id FROM messages AS m JOIN message_turns AS t USING (id)
    WHERE m.session_id = :session AND m.role = 'user' AND m.id >= :first)
"""
# The message that was sent in the place of an edited one is the next one of the user.
_SAME_TEXT = """
SELECT message_id FROM interaction_log
WHERE session_id = :session AND message_id != :message AND user_input = :text
UNION
SELECT id FROM messages
WHERE content = :text AND id = (SELECT min(id) FROM messages
    WHERE session_id = :session AND role = 'user' AND id > :message)
AND EXISTS (SELECT 1 FROM interaction_log
    WHERE session_id = :session AND message_id = :message)
ORDER BY 1
"""


def read_edited(
    conn: sqlite3.Connection, session_id: str, message_id: int
) -> tuple[str, str, str, str, bool] | None:
    """Return a user's message that an edit removed.

    Args:
        conn: The connection to ``sessions.db``.
        session_id: The conversation that had the message.
        message_id: The message.

    Returns:
        Its text, that of the answer, when the turn ended, the turn's id, and whether it is
        forgotten, or None if the log has no such message.
    """
    row = conn.execute(
        "SELECT user_input, agent_output, ts, turn_id,"
        " EXISTS (SELECT 1 FROM forgotten_messages AS f WHERE f.message_id = l.message_id)"
        " FROM interaction_log AS l WHERE session_id = ? AND message_id = ?",
        (session_id, message_id),
    ).fetchone()
    if row is None:
        return None
    return (str(row[0]), str(row[1] or ""), str(row[2]), str(row[3]), bool(row[4]))


def read_session(conn: sqlite3.Connection, message_id: int) -> str | None:
    """Return the conversation that had a user's message before an edit, or None."""
    row = conn.execute(
        "SELECT session_id FROM interaction_log WHERE message_id = ?", (message_id,)
    ).fetchone()
    return None if row is None else str(row[0])


def read_removed(conn: sqlite3.Connection, erased: str) -> list[tuple[str, int, str, str]]:
    """Return every turn that an edit removed and that still has its text.

    Args:
        conn: The connection to ``sessions.db``.
        erased: The text that an erased message has.

    Returns:
        Each turn's conversation, the id of its user's message, that message, and the answer.
    """
    rows = conn.execute(
        "SELECT session_id, message_id, user_input, agent_output FROM interaction_log"
        " WHERE message_id IS NOT NULL AND user_input IS NOT ?",
        (erased,),
    )
    return [(str(row[0]), int(row[1]), str(row[2]), str(row[3] or "")) for row in rows]


def find_same_text(
    conn: sqlite3.Connection, session_id: str, message_id: int, text: str
) -> list[int]:
    """Return the other messages that are the same one, sent again by an edit or a retry.

    Args:
        conn: The connection to ``sessions.db``.
        session_id: The conversation.
        message_id: The message, which the conversation holds or an edit removed.
        text: What it says.

    Returns:
        The ids of the removed messages with this text, and that of the message that was
        sent in the place of this one if it has this text too.
    """
    values = {"session": session_id, "message": message_id, "text": text}
    return [int(row[0]) for row in conn.execute(_SAME_TEXT, values)]


def read_forgotten(conn: sqlite3.Connection, erased: str) -> list[tuple[int, str]]:
    """Return the forgotten messages that an edit removed and that still have their text.

    Args:
        conn: The connection to ``sessions.db``.
        erased: The text that an erased message has.

    Returns:
        Each message's id, and its session's.
    """
    rows = conn.execute(
        "SELECT message_id, session_id FROM interaction_log JOIN forgotten_messages"
        " USING (message_id) WHERE user_input IS NOT ? ORDER BY message_id",
        (erased,),
    )
    return [(int(row[0]), str(row[1])) for row in rows]


def has_unnamed(conn: sqlite3.Connection, session_id: str, erased: str) -> bool:
    """Return whether the log has edited messages of a conversation that have no id.

    Args:
        conn: The connection to ``sessions.db``.
        session_id: The conversation.
        erased: The text that an erased message has.
    """
    found = conn.execute(
        "SELECT 1 FROM interaction_log WHERE session_id = ? AND rewound_at IS NOT NULL"
        " AND message_id IS NULL AND user_input IS NOT ?",
        (session_id, erased),
    )
    return found.fetchone() is not None
