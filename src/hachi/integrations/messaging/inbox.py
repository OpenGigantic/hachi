"""Remembers which chat messages Hachi accepted, so that it never works on one twice.

A chat service delivers a message again when Hachi doesn't confirm it in time, and after a
restart. The inbox keeps the id of each message and how far Hachi got with it, but not its
text, in ``channels.db``.
"""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING

from hachi.core.config import get_hachi_paths

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

# WhatsApp repeats a delivery for up to 7 days, and Telegram for one.
_KEPT_FOR = timedelta(days=14)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS accepted_messages (
    source      TEXT NOT NULL,
    message_id  TEXT NOT NULL,
    sender_id   TEXT NOT NULL,
    state       TEXT NOT NULL,
    run_id      TEXT NOT NULL,
    accepted_at TEXT NOT NULL,
    PRIMARY KEY (source, message_id)
)
"""


class Delivery(StrEnum):
    """What Hachi knows about a message that a chat service delivers."""

    NEW = "new"
    REPEATED = "repeated"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True, slots=True)
class Interruption:
    """What Hachi left unfinished for one sender when it stopped.

    Attributes:
        sender_id: The sender.
        started: The messages that Hachi was working on.
        waiting: The messages that it hadn't started on.
    """

    sender_id: str
    started: int = 0
    waiting: int = 0

    def notice(self) -> str:
        """Tell the sender what happened to their messages, and what to do next."""
        if not self.started:
            return (
                "Hachi stopped before it could start on your last message, so nothing was done. "
                "Send it again."
            )
        later = (
            " It didn't start on what you sent after that, so send that again too."
            if self.waiting
            else ""
        )
        return (
            "Your last request was interrupted, because Hachi stopped while it was working on "
            "it. Part of it may already be done, so check that before you send it again." + later
        )


class MessageInbox:
    """The accepted messages of one source, such as one Telegram bot.

    Each call opens the database for itself, so threads can share an inbox. An inbox stands
    for one run of the program: unfinished messages of another run were interrupted.
    """

    def __init__(self, source: str, db_path: Path | None = None) -> None:
        """Name the source, without opening the database.

        Args:
            source: Where the messages come from. Ids are compared within one source.
            db_path: The database file. Defaults to ``channels.db`` in the state folder.
        """
        self._source = source
        self._db_path = db_path
        self._run_id = uuid.uuid4().hex

    def accept(self, message_id: str, sender_id: str) -> Delivery:
        """Record a message before any work on it starts.

        Returns:
            ``NEW`` if Hachi should work on it. ``INTERRUPTED`` if it stopped while it did,
            or before it could. ``REPEATED`` if it is done or being worked on.
        """
        now = datetime.now(UTC)
        with self._database() as db:
            db.execute(
                "DELETE FROM accepted_messages WHERE accepted_at < ?",
                ((now - _KEPT_FOR).isoformat(),),
            )
            added = db.execute(
                "INSERT OR IGNORE INTO accepted_messages VALUES (?, ?, ?, 'waiting', ?, ?)",
                (self._source, message_id, sender_id, self._run_id, now.isoformat()),
            ).rowcount
            if added:
                return Delivery.NEW
            state, run_id = db.execute(
                "SELECT state, run_id FROM accepted_messages WHERE source = ? AND message_id = ?",
                (self._source, message_id),
            ).fetchone()
        unfinished = state != "done" and run_id != self._run_id
        return Delivery.INTERRUPTED if unfinished else Delivery.REPEATED

    def start(self, message_id: str) -> None:
        """Record that the work on a message starts, so that a restart doesn't repeat it."""
        self._write(
            "UPDATE accepted_messages SET state = 'started' WHERE source = ? AND message_id = ?",
            message_id,
        )

    def finish(self, message_id: str) -> None:
        """Record that the sender has the answer, and forget who the sender is."""
        self._write(
            "UPDATE accepted_messages SET state = 'done', sender_id = '' "
            "WHERE source = ? AND message_id = ?",
            message_id,
        )

    def give_up(self, message_id: str) -> None:
        """Record that the work on a message failed, so a repeated delivery is INTERRUPTED."""
        self._write(
            "UPDATE accepted_messages SET run_id = '' WHERE source = ? AND message_id = ?",
            message_id,
        )

    def interruptions(self) -> list[Interruption]:
        """Return what an earlier run left unfinished, one entry for each sender."""
        with self._database() as db:
            rows = db.execute(
                "SELECT sender_id, SUM(state = 'started'), SUM(state = 'waiting') "
                "FROM accepted_messages WHERE source = ? AND state != 'done' AND run_id != ? "
                "GROUP BY sender_id ORDER BY MIN(accepted_at)",
                (self._source, self._run_id),
            ).fetchall()
        return [Interruption(*row) for row in rows]

    def settle(self, interruption: Interruption) -> None:
        """Record that a sender knows what an earlier run left unfinished."""
        with self._database() as db:
            db.execute(
                "UPDATE accepted_messages SET state = 'done', sender_id = '' "
                "WHERE source = ? AND sender_id = ? AND run_id != ?",
                (self._source, interruption.sender_id, self._run_id),
            )

    def _write(self, statement: str, message_id: str) -> None:
        with self._database() as db:
            db.execute(statement, (self._source, message_id))

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        path = self._db_path or get_hachi_paths().channels_db
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            db.execute(_SCHEMA)
            yield db
