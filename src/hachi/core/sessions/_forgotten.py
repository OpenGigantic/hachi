"""Messages that the user took back, so Hachi no longer uses them.

A forgotten message stays in its conversation, and nothing recalls it. An erased one also
loses its text, wherever ``sessions.db`` keeps it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3

ERASED = "[This text was erased.]"
#: How much of a message ``sessions.db`` keeps.
MAX_MESSAGE_CHARS = 50_000

CREATE_TABLE = (
    "CREATE TABLE IF NOT EXISTS forgotten_messages (message_id INTEGER PRIMARY KEY) WITHOUT ROWID"
)
# A user's message and what follows it, up to the next message of the user.
_READ_TURN = """
SELECT id, role, content FROM messages
WHERE session_id = :session AND id >= :message AND id < coalesce(
    (SELECT min(id) FROM messages
     WHERE session_id = :session AND id > :message AND role = 'user'), id + 1)
AND EXISTS (SELECT 1 FROM messages WHERE id = :message AND session_id = :session)
ORDER BY id
"""


def forget_turn(conn: sqlite3.Connection, session_id: str, message_id: int, *, erase: bool) -> bool:
    """Forget a user's message and its answer, in the open transaction.

    Args:
        conn: The connection to ``sessions.db``.
        session_id: The session that must hold the message.
        message_id: The user's message.
        erase: Also replace the text of both with :data:`ERASED`.

    Returns:
        Whether the session holds that message.
    """
    key = {"session": session_id, "message": message_id}
    turn = [tuple(row) for row in conn.execute(_READ_TURN, key)]
    for row_id, _role, _text in turn:
        conn.execute("INSERT OR IGNORE INTO forgotten_messages VALUES (?)", (row_id,))
    if turn and erase:
        _erase_messages(conn, session_id, turn)
        _erase_title(conn, session_id, message_id)
        drop_replies(conn, session_id)
    return bool(turn)


def read_kept(conn: sqlite3.Connection) -> list[tuple[int, str]]:
    """Return the forgotten messages of the user that still have their text, oldest first.

    Args:
        conn: The connection to ``sessions.db``.

    Returns:
        Each message's id, and its session's.
    """
    rows = conn.execute(
        "SELECT id, session_id FROM messages JOIN forgotten_messages ON message_id = id"
        " WHERE role = 'user' AND content IS NOT ? ORDER BY id",
        (ERASED,),
    )
    return [(int(row[0]), str(row[1])) for row in rows]


def _erase_messages(
    conn: sqlite3.Connection, session_id: str, turn: list[tuple[int, str, str | None]]
) -> None:
    for row_id, role, text in turn:
        if role in ("user", "assistant"):  # The word index holds the text of these.
            conn.execute(
                "INSERT INTO turn_text(turn_text, rowid, content) VALUES ('delete', ?, ?)",
                (row_id, text),
            )
            conn.execute("INSERT INTO turn_text(rowid, content) VALUES (?, ?)", (row_id, ERASED))
            conn.execute("DELETE FROM turn_pieces WHERE rowid = ?", (row_id,))
        conn.execute("UPDATE messages SET content = ? WHERE id = ?", (ERASED, row_id))
    # Merging drops the words that belonged only to these messages.
    conn.execute("INSERT INTO turn_text(turn_text) VALUES ('optimize')")
    conn.execute("INSERT INTO turn_pieces(turn_pieces) VALUES ('optimize')")
    conn.execute(
        "UPDATE interaction_log SET user_input = ?, agent_output = ?, memory_hits = '[]'"
        " WHERE session_id = ? AND substr(user_input, 1, ?) = ?",  # Old rows have all of it.
        (ERASED, ERASED, session_id, MAX_MESSAGE_CHARS, turn[0][2]),
    )


def _erase_title(conn: sqlite3.Connection, session_id: str, message_id: int) -> None:
    """Drop the title if this message started the conversation, because it sums it up."""
    conn.execute(
        "UPDATE sessions SET title = NULL WHERE id = ? AND ? ="
        " (SELECT min(id) FROM messages WHERE session_id = ? AND role = 'user')",
        (session_id, message_id, session_id),
    )


def drop_replies(conn: sqlite3.Connection, session_id: str) -> None:
    """Remove the whole answers that are kept for a client that sends a request again.

    They are kept by the id that the client uses, which the session names.
    """
    conn.execute(
        "DELETE FROM idempotency_keys WHERE session_id IN"
        " (?1, (SELECT gateway_session_id FROM sessions WHERE id = ?1))",
        (session_id,),
    )


def drop_recalled(conn: sqlite3.Connection, texts: list[str]) -> None:
    """Remove what earlier turns recalled from the log, where it repeats one of *texts*."""
    for text in filter(None, texts):
        conn.execute(
            "UPDATE interaction_log SET memory_hits = (SELECT json_group_array(value)"
            " FROM json_each(memory_hits) WHERE instr(value, ?1) = 0)"
            " WHERE EXISTS (SELECT 1 FROM json_each(memory_hits) WHERE instr(value, ?1) > 0)",
            (text,),
        )


def read_logged_digests(conn: sqlite3.Connection) -> list[str]:
    """Return the digests that earlier turns recalled, if the log has their text.

    0.4.0 logged it. Newer entries name a digest by its id (BB-725).
    """
    rows = conn.execute(
        "SELECT DISTINCT value FROM interaction_log, json_each(memory_hits)"
        " WHERE instr(memory_hits, '\"Episode: ') > 0 AND value GLOB 'Episode: [0-9]* turn(s)*'"
    )
    return [str(text) for (text,) in rows]
