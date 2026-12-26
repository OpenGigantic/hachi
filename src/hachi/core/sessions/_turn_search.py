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
from typing import TYPE_CHECKING, Any

from hachi.core.security import UNTRUSTED_MARK
from hachi.core.sessions import _declined, _edited_messages, _forgotten, _repeats
from hachi.core.sessions._message_turns import MessageTurns
from hachi.core.sessions._turn_pieces import add_pieces, create_pieces
from hachi.core.sessions._turn_spans import TurnSpan, build_span
from hachi.core.storage import FTS_TOKENIZER, match_any_word

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from hachi.core.sessions._open import ConnectionLock

# A user's message starts the text of each attached file with this, the file's name, and "]".
ATTACHED_FILE = "[Attached file: "
# Hachi starts a message with this when it wakes a paused task with a result from outside.
RESUMED_TASK = "[RESUME] "
# Where a person types to Hachi. Any other surface can pass on someone else's text.
_TYPED_SURFACES = frozenset({"cli", "tui", "web"})

# The index reads its text from the view, so tool output never reaches it.
_SCHEMA = (
    "CREATE VIEW turns AS SELECT id, content FROM messages WHERE role IN ('user', 'assistant')",
    "CREATE VIRTUAL TABLE turn_text USING fts5("
    f'content, content=turns, content_rowid=id, tokenize="{FTS_TOKENIZER}")',
    # What a message's own text says about it. A user's message is typed unless the text is
    # marked as something else, and nothing here tells which tools an answer used.
    f"""CREATE VIEW logged_origin AS
    SELECT id, session_id, is_typed, role = 'user' AND (NOT is_typed OR has_file) AS has_outside,
        CASE role WHEN 'user' THEN '[]' END AS tools
    FROM (
        SELECT id, session_id, role, instr(content, '{ATTACHED_FILE}') > 0 AS has_file,
            role = 'user'
                AND instr(content, '{RESUMED_TASK}') != 1
                AND instr(
                    substr(content, 1, instr(content || '{ATTACHED_FILE}', '{ATTACHED_FILE}')),
                    '{UNTRUSTED_MARK}'
                ) = 0 AS is_typed
        FROM messages WHERE role IN ('user', 'assistant')
    )""",  # noqa: S608 (constants of this program, which a view can't take as parameters)
    "CREATE TABLE turn_origin (message_id INTEGER PRIMARY KEY, session_id TEXT NOT NULL,"
    " from_user INTEGER NOT NULL, holds_outside_text INTEGER NOT NULL, tools TEXT)",
    "CREATE INDEX turn_origin_session ON turn_origin(session_id, message_id)",
    "CREATE TRIGGER turn_added AFTER INSERT ON messages"
    " WHEN new.role IN ('user', 'assistant') BEGIN"
    " INSERT INTO turn_text(rowid, content) VALUES (new.id, new.content);"
    # Until ``record_origin`` runs, nobody knows who sent the message (BB-381).
    " INSERT INTO turn_origin SELECT id, session_id, 0, new.role = 'user', tools"
    " FROM logged_origin WHERE id = new.id; END",
    "CREATE TRIGGER turn_removed AFTER DELETE ON messages"
    " WHEN old.role IN ('user', 'assistant') BEGIN"
    " INSERT INTO turn_text(turn_text, rowid, content)"
    " VALUES ('delete', old.id, old.content);"
    " DELETE FROM turn_origin WHERE message_id = old.id; END",
    # The log repeats the session's text. Merging the index then drops the words that
    # belonged only to the deleted messages, which it otherwise keeps for a while.
    "CREATE TRIGGER session_removed AFTER DELETE ON sessions BEGIN"
    " DELETE FROM interaction_log WHERE session_id = old.id;"
    " INSERT INTO turn_text(turn_text) VALUES ('optimize'); END",
    "INSERT INTO turn_text(turn_text) VALUES ('rebuild')",
    "INSERT INTO turn_origin SELECT * FROM logged_origin",
)
_TURN = """
SELECT m.id, m.session_id, m.role, m.content, m.timestamp, o.from_user,
    (SELECT max(e.holds_outside_text) FROM turn_origin AS e
        WHERE e.session_id = o.session_id AND e.message_id <= o.message_id),
    (SELECT json_group_array(json(e.tools)) FROM turn_origin AS e
        WHERE e.session_id = o.session_id AND e.message_id <= o.message_id),
    EXISTS (SELECT 1 FROM forgotten_messages AS f WHERE f.message_id = m.id),
    EXISTS (SELECT 1 FROM declined_messages AS d WHERE d.message_id = m.id)
"""
_USABLE = (
    "NOT IN (SELECT message_id FROM forgotten_messages"
    " UNION ALL SELECT message_id FROM declined_messages)"
)
# A message can match in both tables, and then both scores count.
_SEARCH = f"""
WITH matches AS (
    SELECT * FROM (SELECT rowid AS id, rank FROM turn_text
        WHERE turn_text MATCH ?1 AND rowid {_USABLE}
        ORDER BY rank LIMIT ?2)
    UNION ALL
    SELECT * FROM (SELECT rowid AS id, rank FROM turn_pieces
        WHERE turn_pieces MATCH ?1 AND rowid {_USABLE}
        ORDER BY rank LIMIT ?2)
), hits AS (
    SELECT id, sum(rank) AS rank FROM matches GROUP BY id ORDER BY sum(rank) LIMIT ?2
)
{_TURN}
FROM hits JOIN messages AS m ON m.id = hits.id JOIN turn_origin AS o ON o.message_id = hits.id
ORDER BY hits.rank
"""  # noqa: S608 (constants of this program)
_MATCH_IN_PERIOD = f"""
WITH matches AS (
    SELECT * FROM (SELECT said.id, turn_text.rank AS rank
        FROM turn_text JOIN messages AS said ON said.id = turn_text.rowid
        WHERE turn_text MATCH ?1 AND said.timestamp >= ?2 AND said.timestamp < ?3
            AND said.id {_USABLE}
        ORDER BY turn_text.rank LIMIT ?4)
    UNION ALL
    SELECT * FROM (SELECT said.id, turn_pieces.rank AS rank
        FROM turn_pieces JOIN messages AS said ON said.id = turn_pieces.rowid
        WHERE turn_pieces MATCH ?1 AND said.timestamp >= ?2 AND said.timestamp < ?3
            AND said.id {_USABLE}
        ORDER BY turn_pieces.rank LIMIT ?4)
), hits AS (
    SELECT id, sum(rank) AS rank FROM matches GROUP BY id ORDER BY sum(rank) LIMIT ?4
)
{_TURN}
FROM hits JOIN messages AS m ON m.id = hits.id JOIN turn_origin AS o ON o.message_id = hits.id
ORDER BY hits.rank
"""  # noqa: S608 (constants of this program)
_HOLDING_TEXT = f"""
{_TURN}
FROM turn_origin AS o JOIN messages AS m ON m.id = o.message_id
WHERE instr(any_case(m.content), any_case(?)) > 0 AND m.timestamp >= ? AND m.timestamp < ?
    AND m.id {_USABLE}
ORDER BY m.id DESC LIMIT ?
"""  # noqa: S608 (constants of this program)
# Every n-th message, so a long period is covered from its start to its end.
_USERS_IN_PERIOD = f"""
WITH said AS (
    SELECT id, row_number() OVER (ORDER BY id) - 1 AS place, count(*) OVER () AS total
    FROM messages WHERE role = 'user' AND timestamp >= ?2 AND timestamp < ?3
        AND id {_USABLE}
)
{_TURN}, said.total
FROM said JOIN messages AS m ON m.id = said.id JOIN turn_origin AS o ON o.message_id = said.id
WHERE said.place * ?1 % said.total < ?1 ORDER BY m.id
"""  # noqa: S608 (constants of this program)
_BY_ID = f"""
{_TURN}
FROM turn_origin AS o JOIN messages AS m ON m.id = o.message_id
WHERE o.session_id = ? AND o.message_id = ?
"""  # noqa: S608 (constants of this program)
_USERS_BY_ID = f"""
{_TURN}
FROM turn_origin AS o JOIN messages AS m ON m.id = o.message_id
WHERE o.message_id = ? AND m.role = 'user'
"""  # noqa: S608 (constants of this program)
_NEWEST_OF_SESSION = f"""
{_TURN}
FROM turn_origin AS o JOIN messages AS m ON m.id = o.message_id
WHERE o.session_id = ? ORDER BY o.message_id DESC LIMIT ?
"""  # noqa: S608 (constants of this program)


@dataclass(frozen=True, slots=True)
class Period:
    """The time to search in. A side without a time is open.

    Attributes:
        since: The first moment.
        until: The first moment after it.
    """

    since: datetime.datetime | None = None
    until: datetime.datetime | None = None

    def _bounds(self) -> tuple[str, str]:
        """Return the two sides as ``messages.timestamp`` writes a time."""
        since = "" if self.since is None else self.since.astimezone(datetime.UTC).isoformat()
        until = "~" if self.until is None else self.until.astimezone(datetime.UTC).isoformat()
        return since, until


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
        from_user: Whether the user typed it. False for an answer, and for text that came in
            through a channel, an app, a schedule, or a resumed task.
        after_outside_text: Whether its session held an attached file or a message that the
            user didn't type by then. An answer can repeat such text.
        is_forgotten: Whether the user took it back. Nothing may use it then.
        is_declined: Whether the model declined to answer it. Nothing may use it then either.
    """

    id: int
    session_id: str
    role: str
    text: str
    said_at: datetime.datetime
    tools: tuple[str, ...] | None
    from_user: bool
    after_outside_text: bool
    is_forgotten: bool = False
    is_declined: bool = False


class TurnStore:
    """What the user and the assistant said in every session, searchable by its words."""

    def __init__(self, conn: sqlite3.Connection, lock: ConnectionLock) -> None:
        """Use an open ``sessions.db``, and index its messages if that was never done.

        Args:
            conn: The session store's connection, with its tables created.
            lock: The lock that guards the connection.
        """
        self._conn = conn
        self._lock = lock
        conn.execute("PRAGMA secure_delete = ON")  # Overwrite deleted text on disk.
        # SQLite's own lower() changes only the letters A to Z.
        conn.create_function("any_case", 1, _fold_case, deterministic=True)
        if not self._is_indexed():
            self._create_index()
        conn.execute(_forgotten.CREATE_TABLE)
        conn.execute(_declined.CREATE_TABLE)
        self.names = MessageTurns(conn, lock)

    def _is_indexed(self) -> bool:
        return self._has_table("turn_text") and self._has_table("turn_pieces")

    def _has_table(self, name: str) -> bool:
        found = self._conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,))
        return found.fetchone() is not None

    def _create_index(self) -> None:
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Another process may have created them during the wait.
            if not self._has_table("turn_text"):
                for statement in _SCHEMA:
                    conn.execute(statement)
            if not self._has_table("turn_pieces"):
                create_pieces(conn)
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
            raise

    def add_message(self, message_id: int | None, role: str, text: str) -> None:
        """Index what a trigger can't, for a message that was just logged.

        The session store calls this in the message's transaction, while it holds the lock.

        Args:
            message_id: The message's id.
            role: Who said it. Only what the user and the assistant say is searchable.
            text: The message.
        """
        if message_id is not None and role in {"user", "assistant"}:
            add_pieces(self._conn, message_id, text)

    def record_origin(
        self, session_id: str, *, surface: str, tools: Sequence[str] | None
    ) -> int | None:
        """Keep where a session's newest message and answer came from.

        Args:
            session_id: The session.
            surface: Where the message was sent, such as ``cli``, ``web``, or ``api``.
            tools: The tools used for the answer, empty if it used none, or None if unknown.

        Returns:
            The message's id if the user typed it, or None.
        """
        is_typed = surface in _TYPED_SURFACES
        used = None if tools is None else json.dumps(list(tools))
        with self._lock:
            self._conn.execute(
                "UPDATE turn_origin SET (from_user, holds_outside_text) ="
                " (SELECT is_typed AND ?, has_outside OR NOT ? FROM logged_origin"
                " WHERE id = message_id) WHERE message_id ="
                " (SELECT MAX(id) FROM messages WHERE session_id = ? AND role = 'user')",
                (is_typed, is_typed, session_id),
            )
            self._conn.execute(
                "UPDATE turn_origin SET tools = ? WHERE message_id ="
                " (SELECT MAX(id) FROM messages WHERE session_id = ? AND role = 'assistant')",
                (used, session_id),
            )
            self._conn.commit()
            typed = self._conn.execute(
                "SELECT message_id FROM turn_origin WHERE from_user AND message_id ="
                " (SELECT MAX(id) FROM messages WHERE session_id = ? AND role = 'user')",
                (session_id,),
            ).fetchone()
        return int(typed[0]) if typed else None

    def mark_declined(self, session_id: str) -> None:
        """Keep a session's newest message out of later requests: the model declined it."""
        with self._lock, self._conn:
            _declined.mark_newest(self._conn, session_id)

    def find(self, session_id: str, message_id: int) -> Turn | None:
        """Return one message of a session, or None if the session doesn't hold it."""
        found = self._read(_BY_ID, (session_id, message_id))
        return found[0] if found else None

    def find_edited(self, session_id: str, message_id: int) -> Turn | None:
        """Return a message that an edit removed from a session, or None.

        Nothing recalls it, and only forgetting reads it.

        Args:
            session_id: The session.
            message_id: The user's message, negated for the answer to it.
        """
        with self._lock:
            edited = _edited_messages.read_edited(self._conn, session_id, abs(message_id))
        if edited is None:
            return None
        question, answer, ended_at, _turn_id, is_forgotten = edited
        return Turn(
            id=message_id,
            session_id=session_id,
            role="user" if message_id > 0 else "assistant",
            text=question if message_id > 0 else answer,
            said_at=_read_time(ended_at),
            tools=None,
            from_user=False,
            after_outside_text=True,
            is_forgotten=is_forgotten,
        )

    def find_same_text(self, message: Turn) -> list[Turn]:
        """Return the other messages that are this one, sent again by an edit or a retry."""
        with self._lock:
            found = _edited_messages.find_same_text(
                self._conn, message.session_id, message.id, message.text
            )
        turns = (
            self.find(message.session_id, each) or self.find_edited(message.session_id, each)
            for each in found
        )
        return [turn for turn in turns if turn is not None]

    def has_unnamed_edits(self, session_id: str) -> bool:
        """Return whether the log has edited messages of a session that nothing can name."""
        with self._lock:
            return _edited_messages.has_unnamed(self._conn, session_id, _forgotten.ERASED)

    def read_span(self, message: Turn) -> TurnSpan:
        """Return the id and the time of the turn that a message of the user began.

        An edited message has no time, so that only its turn's id finds what is its own.
        """
        with self._lock:
            edited = _edited_messages.read_edited(self._conn, message.session_id, message.id)
            if edited is not None:
                return TurnSpan(message.session_id, edited[3], after="", after_any="", until="")
            [(turn_id, previous, previous_any)] = self._conn.execute(
                "SELECT (SELECT turn_id FROM message_turns WHERE id = ?1), (SELECT timestamp"
                " FROM messages WHERE session_id = ?2 AND id < ?1 ORDER BY id DESC LIMIT 1),"
                " (SELECT timestamp FROM messages WHERE id < ?1 ORDER BY id DESC LIMIT 1)",
                (message.id, message.session_id),
            ).fetchall()
        ends = (
            _read_time(previous) if previous else None,
            _read_time(previous_any) if previous_any else None,
        )
        return build_span(message.session_id, turn_id or "", ends, message.said_at)

    def forget(self, session_id: str, message_id: int, *, erase: bool = False) -> bool:
        """Stop using a message of the user and the answer to it.

        Both stay in the conversation, but no search returns them.

        Args:
            session_id: The session.
            message_id: The user's message.
            erase: Also replace their text, on disk too, wherever ``sessions.db`` keeps it.

        Returns:
            Whether the session holds that message.
        """
        with self._lock, self._conn:
            return _forgotten.forget_turn(self._conn, session_id, message_id, erase=erase)

    def find_repeats(self, fact: str) -> list[Turn]:
        """Find the user's messages that say what a fact says, or whose answers do."""
        with self._lock:
            repeats = [each for each in _repeats.find_repeats(self._conn, fact) if each.is_sure]
        found = (self.find_message(repeat.asked) for repeat in repeats)
        return [turn for turn in found if turn is not None and not turn.is_forgotten]

    def find_possible_repeats(self, fact: str, limit: int) -> list[tuple[int, Turn]]:
        """Find the messages and answers that may say what a fact says.

        Args:
            fact: The fact's text.
            limit: The most turns to return.

        Returns:
            The id of the user's message, and that message or the answer to it, the likeliest
            turns first. A turn is there twice if both have words of the fact.
        """
        with self._lock:
            repeats = _repeats.find_repeats(self._conn, fact)
        found: list[tuple[int, Turn]] = []
        for repeat in repeats:
            asked = self.find_message(repeat.asked)
            if asked is None or asked.is_forgotten or limit <= 0:
                continue
            limit -= 1
            having = (
                self.find(repeat.session_id, each) or self.find_edited(repeat.session_id, each)
                for each in repeat.having
            )
            found += [(asked.id, turn) for turn in having if turn is not None]
        return found

    def find_mentions(self, words: Sequence[str]) -> list[Turn]:
        """Find the user's messages that have most of some words, or whose answers do.

        Args:
            words: Lowercase words, as :func:`~hachi.core.storage.read_words` returns them.

        Returns:
            The messages, newest first.
        """
        with self._lock:
            mentions = _repeats.find_mentions(self._conn, words)
        found = (self.find_message(message_id) for message_id in sorted(mentions, reverse=True))
        return [turn for turn in found if turn is not None and not turn.is_forgotten]

    def find_message(self, message_id: int) -> Turn | None:
        """Return a message of the user by its id alone, also one that an edit removed."""
        found = self._read(_USERS_BY_ID, (message_id,))
        if found:
            return found[0]
        with self._lock:
            session_id = _edited_messages.read_session(self._conn, message_id)
        return None if session_id is None else self.find_edited(session_id, message_id)

    def read_forgotten(self) -> list[Turn]:
        """Return the messages the user took back that still have their text, oldest first.

        Those that an edit removed from their conversation are among them.
        """
        with self._lock:
            kept = _forgotten.read_kept(self._conn)
            kept += _edited_messages.read_forgotten(self._conn, _forgotten.ERASED)
        found = (
            self.find(session_id, message_id) or self.find_edited(session_id, message_id)
            for message_id, session_id in sorted(kept)
        )
        return [turn for turn in found if turn is not None]

    def drop_replies(self, session_ids: Collection[str]) -> None:
        """Remove the answers kept to replay for clients of some conversations."""
        with self._lock, self._conn:
            for session_id in session_ids:
                _forgotten.drop_replies(self._conn, session_id)

    def drop_recalled(self, texts: list[str]) -> None:
        """Remove what past turns recalled from the interaction log, if it repeats a text."""
        with self._lock, self._conn:
            _forgotten.drop_recalled(self._conn, texts)

    def read_logged_digests(self) -> list[str]:
        """Return the digests whose text the interaction log has, from an older version."""
        with self._lock:
            return _forgotten.read_logged_digests(self._conn)

    def read_openings(self, session_ids: Collection[str]) -> set[str]:
        """Return how each message of the user in some conversations begins."""
        with self._lock:
            return _forgotten.read_openings(self._conn, session_ids)

    def overwrite_deleted(self) -> None:
        """Take deleted text out of the database's write-ahead log too.

        Another process that reads at the same moment can delay this until it is done.
        """
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def search(self, query: str, limit: int, period: Period | None = None) -> list[Turn]:
        """Find the messages that share the most, and the rarest, words with *query*.

        Args:
            query: The text to search for.
            limit: The most messages to return.
            period: Find only what was said in it.

        Returns:
            The messages, best match first.
        """
        expression = match_any_word(query)
        if not expression:
            return []
        if period is None:
            return self._read(_SEARCH, (expression, limit))
        return self._read(_MATCH_IN_PERIOD, (expression, *period._bounds(), limit))

    def find_text(self, text: str, limit: int, period: Period) -> list[Turn]:
        """Find the messages that hold *text* letter for letter, newest first.

        This finds a part of a word, and words of a language written without spaces.

        Args:
            text: The text, in any case.
            limit: The most messages to return.
            period: Find only what was said in it.
        """
        return self._read(_HOLDING_TEXT, (text, *period._bounds(), limit))

    def read_period(self, period: Period, limit: int) -> tuple[list[Turn], int]:
        """Return what users wrote in a period, oldest first, and how many messages that was.

        Args:
            period: The period.
            limit: The most messages to return. When there are more, they are spread over it.
        """
        since, until = period._bounds()
        with self._lock:
            rows = self._conn.execute(_USERS_IN_PERIOD, (limit, since, until)).fetchall()
        return [_read_turn(row) for row in rows], rows[0][-1] if rows else 0

    def read_newest(self, session_id: str, limit: int) -> list[Turn]:
        """Return a session's newest messages, newest first, with the forgotten ones.

        Args:
            session_id: The session.
            limit: The most messages to return.
        """
        return self._read(_NEWEST_OF_SESSION, (session_id, limit))

    def _read(self, query: str, values: tuple[str | int, ...]) -> list[Turn]:
        with self._lock:
            rows = self._conn.execute(query, values).fetchall()
        return [_read_turn(row) for row in rows]


def _fold_case(text: str | None) -> str:
    return (text or "").casefold()


def _read_turn(row: tuple[Any, ...]) -> Turn:
    return Turn(
        id=row[0],
        session_id=row[1],
        role=row[2],
        text=row[3],
        said_at=_read_time(row[4]),
        from_user=bool(row[5]),
        after_outside_text=bool(row[6]),
        tools=_read_tools(row[7]),
        is_forgotten=bool(row[8]),
        is_declined=bool(row[9]),
    )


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
