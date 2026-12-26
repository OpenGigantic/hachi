"""Messages that the user took back, so Hachi no longer uses them.

A forgotten message stays in its conversation, and nothing recalls it. An erased one also
loses its text, wherever ``sessions.db`` keeps it.
"""

from __future__ import annotations

import json
import re
from functools import cache
from typing import TYPE_CHECKING

from hachi.core.sessions import _edited_messages

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Collection, Iterator

ERASED = "[This text was erased.]"
#: How much of a message ``sessions.db`` keeps.
MAX_MESSAGE_CHARS = 50_000

CREATE_TABLE = (
    "CREATE TABLE IF NOT EXISTS forgotten_messages (message_id INTEGER PRIMARY KEY) WITHOUT ROWID"
)
# How much of a message tells which digest repeats it. A digest has 120 characters of each.
_OPENING_CHARS = 200
# How the digest of a conversation begins.
_DIGEST = re.compile(r"Episode: \d+ turn\(s\)")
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
    """Forget a user's message and its answer, in one transaction, which the caller ends.

    A message that an edit removed has its text only in the log, and is forgotten there.

    Args:
        conn: The connection to ``sessions.db``.
        session_id: The session that holds the message, or held it before an edit.
        message_id: The user's message.
        erase: Also replace the text of both with :data:`ERASED`.

    Returns:
        Whether the session holds or held that message.
    """
    if not conn.in_transaction:
        # Another erasure must not change the text between the read and the write, because
        # the word index has to be told the text that it holds.
        conn.execute("BEGIN IMMEDIATE")
    key = {"session": session_id, "message": message_id}
    turn = [tuple(row) for row in conn.execute(_READ_TURN, key)]
    for row_id, _role, _text in turn:
        conn.execute("INSERT OR IGNORE INTO forgotten_messages VALUES (?)", (row_id,))
    if turn and erase:
        _erase_messages(conn, session_id, turn)
        _erase_title(conn, session_id, message_id)
        drop_replies(conn, session_id)
    return bool(turn) or _forget_edited(conn, session_id, message_id, erase=erase)


def _forget_edited(
    conn: sqlite3.Connection, session_id: str, message_id: int, *, erase: bool
) -> bool:
    edited = _edited_messages.read_edited(conn, session_id, message_id)
    if edited is None:
        return False
    conn.execute("INSERT OR IGNORE INTO forgotten_messages VALUES (?)", (message_id,))
    if erase:
        conn.execute(  # By its id, because another turn can have the same words.
            "UPDATE interaction_log SET user_input = ?, agent_output = ?, memory_hits = '[]'"
            " WHERE session_id = ? AND message_id = ?",
            (ERASED, ERASED, session_id, message_id),
        )
        _merge_indexes(conn)  # The edit left the words in the indexes.
        _erase_title(conn, session_id, message_id)
        drop_replies(conn, session_id)
    return True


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
    _merge_indexes(conn)
    conn.execute(
        "UPDATE interaction_log SET user_input = ?, agent_output = ?, memory_hits = '[]'"
        " WHERE session_id = ? AND substr(user_input, 1, ?) = ?",  # Old rows have all of it.
        (ERASED, ERASED, session_id, MAX_MESSAGE_CHARS, turn[0][2]),
    )


def _merge_indexes(conn: sqlite3.Connection) -> None:
    # Merging drops the words that belonged only to messages that are gone.
    conn.execute("INSERT INTO turn_text(turn_text) VALUES ('optimize')")
    conn.execute("INSERT INTO turn_pieces(turn_pieces) VALUES ('optimize')")


def _erase_title(conn: sqlite3.Connection, session_id: str, message_id: int) -> None:
    """Drop the title if this message started the conversation, because it sums it up."""
    conn.execute(
        "UPDATE sessions SET title = NULL WHERE id = ?1 AND ?2 <= coalesce("
        "(SELECT min(id) FROM messages WHERE session_id = ?1 AND role = 'user'), ?2)",
        (session_id, message_id),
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
    """Remove what earlier turns recalled from the log, where it repeats one of *texts*.

    Others can write while this looks through the log. A row that they change meanwhile is
    read again, so that neither change is lost.
    """
    wanted = [text for text in texts if text]

    @cache  # Many turns recall the same facts.
    def _is_gone(hit: str) -> bool:
        return any(text in hit for text in wanted)

    while wanted:
        changed = [
            (json.dumps([hit for hit in hits if not _is_gone(hit)]), row_id, logged)
            for row_id, logged, hits in _read_recalled(conn, "[")
            if any(_is_gone(hit) for hit in hits)
        ]
        if not changed:
            return
        # This begins the transaction, so a second look would find the rows that are left.
        written = conn.executemany(
            "UPDATE interaction_log SET memory_hits = ? WHERE id = ? AND memory_hits = ?", changed
        )
        if written.rowcount == len(changed):
            return


def read_logged_digests(conn: sqlite3.Connection) -> list[str]:
    """Return the digests that earlier turns recalled, if the log has their text.

    0.4.0 logged it. Newer entries name a digest by its id (BB-725).
    """
    rows = _read_recalled(conn, '"Episode: ')
    return list({hit for _id, _json, hits in rows for hit in hits if _DIGEST.match(hit)})


def _read_recalled(conn: sqlite3.Connection, part: str) -> Iterator[tuple[str, str, list[str]]]:
    """Yield the id and the JSON of each log row that has *part*, and what its turn recalled.

    Python decodes the JSON, because SQLite can't return half of an emoji.
    """
    rows = conn.execute(
        "SELECT id, memory_hits FROM interaction_log"
        " WHERE memory_hits != '[]' AND instr(memory_hits, ?) > 0",
        (part,),
    )
    for row_id, logged in rows:
        yield row_id, logged, [str(hit) for hit in json.loads(logged)]


def read_openings(conn: sqlite3.Connection, session_ids: Collection[str]) -> set[str]:
    """Return how each message of the user in some conversations begins.

    The log of a conversation is swept after a while, and its messages stay. So both count.
    """
    rows = conn.execute(
        "WITH chosen AS (SELECT value FROM json_each(?))"
        " SELECT content FROM messages WHERE role = 'user' AND session_id IN chosen"
        " UNION ALL SELECT user_input FROM interaction_log WHERE session_id IN chosen",
        (json.dumps(list(session_ids)),),
    )
    return {_shorten(text.strip()) for (text,) in rows if text is not None}


def _shorten(text: str) -> str:
    # The mark keeps blanks at the cut, which a digest would leave out.
    return text if len(text) <= _OPENING_CHARS else f"{text[:_OPENING_CHARS]}…"
