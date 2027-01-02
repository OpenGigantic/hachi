"""The link between a gateway session and the conversation it is saved as.

A gateway session has an id of its own, which its clients use. ``sessions.db`` keeps that
id next to the conversation, so a gateway that restarts can carry on where a client left
off (BB-1439).
"""

from __future__ import annotations

import datetime
import sqlite3
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.storage import LiveMarks

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager

    from hachi.core.sessions._open import ConnectionLock

_COLUMNS = {
    "gateway_session_id": "TEXT",
    "closed_at": "TEXT",
    "runs": "INTEGER NOT NULL DEFAULT 0",
    "surface": "TEXT",
    "request_tokens": "INTEGER NOT NULL DEFAULT 0",
}
_FILE = "SELECT file FROM pragma_database_list WHERE name = 'main'"
_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_sessions_gateway_session_id ON sessions(gateway_session_id)"
)


@dataclass(frozen=True, slots=True)
class SavedSession:
    """A saved conversation, and who may carry it on.

    Attributes:
        saved_id: The conversation's id in ``sessions.db``.
        gateway_id: The id that gateway clients use for it. A conversation from before
            the link was kept has none, so this is its saved id.
        owner_token_hash: The digest of the token that created it, or None if none was saved.
        is_closed: Whether a client closed it, which is final.
    """

    saved_id: str
    gateway_id: str
    owner_token_hash: str | None
    is_closed: bool


@dataclass(frozen=True, slots=True)
class ReopenedSession:
    """What an agent needs to know to carry on a saved conversation.

    Attributes:
        run: How many agents have run this conversation, including the new one.
        total_tokens: The tokens it has used so far.
        total_cost_usd: What it has cost so far.
        has_title: Whether it has a title already.
        surface: Where its messages are sent from, such as ``web``. It is ``api`` when that
            wasn't saved, so nobody's text passes for what the user typed.
        request_tokens: The tokens it has used since a person last sent a message, without
            those that the provider read from its cache.
    """

    run: int
    total_tokens: int
    total_cost_usd: float
    has_title: bool
    surface: str
    request_tokens: int = 0


class SessionLinks:
    """Which gateway session each saved conversation belongs to."""

    def __init__(self, conn: sqlite3.Connection, lock: ConnectionLock) -> None:
        """Use an open ``sessions.db``, and add the link's columns if it has none.

        Args:
            conn: The session store's connection, with its tables created.
            lock: The lock that guards the connection.
        """
        self._conn = conn
        self._lock = lock
        self._runs: dict[str, int] = {}  # The run that this store's agent started, by saved id.
        self._open = LiveMarks(Path(f"{self._conn.execute(_FILE).fetchone()[0]}.open"))
        self._held = ExitStack()
        if self._missing_columns():
            self._add_columns()

    def _missing_columns(self) -> list[str]:
        found = {row[1] for row in self._conn.execute("PRAGMA table_info(sessions)")}
        return [name for name in _COLUMNS if name not in found]

    def _add_columns(self) -> None:
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in self._missing_columns():  # Another process may have added them.
                conn.execute(f"ALTER TABLE sessions ADD COLUMN {name} {_COLUMNS[name]}")
            conn.execute(_INDEX)
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
            raise

    def link(self, saved_id: str, gateway_id: str) -> int:
        """Save which gateway session a new conversation belongs to, and return its run, 1.

        Args:
            saved_id: The conversation, which has just started.
            gateway_id: The gateway session. It moves here if it had another conversation.
        """
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET gateway_session_id = NULL WHERE gateway_session_id = ?",
                (gateway_id,),
            )
            self._conn.execute(
                "UPDATE sessions SET gateway_session_id = ?, runs = 1 WHERE id = ?",
                (gateway_id, saved_id),
            )
            self._conn.commit()
            self._runs[saved_id] = 1
        return 1

    def find_started_before(self, cutoff_iso: str) -> list[str]:
        """Return the saved ids of the conversations that started before a time.

        Args:
            cutoff_iso: The time in ISO format, as for ``SessionStore.delete_sessions_before``.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM sessions WHERE started_at < ?", (cutoff_iso,)
            ).fetchall()
        return [str(row[0]) for row in rows]

    def save_surface(self, gateway_id: str, surface: str) -> None:
        """Save where the messages of a gateway session are sent from.

        Args:
            gateway_id: The gateway session.
            surface: What its client said when it opened the session, such as ``web``.
        """
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET surface = ? WHERE gateway_session_id = ?",
                (surface, gateway_id),
            )
            self._conn.commit()

    def find(self, session_id: str) -> SavedSession | None:
        """Return the saved conversation that *session_id* names, or None.

        Args:
            session_id: A saved id or a gateway session's id.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT id, COALESCE(gateway_session_id, id), owner_token_hash, closed_at"
                " FROM sessions WHERE id = ? OR gateway_session_id = ? LIMIT 1",
                (session_id, session_id),
            ).fetchone()
        if row is None:
            return None
        return SavedSession(str(row[0]), str(row[1]), row[2], row[3] is not None)

    def reopen(self, saved_id: str, gateway_id: str, model: str) -> ReopenedSession | None:
        """Start another run of a conversation, for an agent that carries it on.

        Args:
            saved_id: The conversation.
            gateway_id: The gateway session the agent serves.
            model: The model the agent uses.

        Returns:
            Where the conversation stands, or None when it isn't this gateway session's,
            so the agent needs a conversation of its own.
        """
        with self._lock:
            updated = self._conn.execute(
                "UPDATE sessions SET runs = runs + 1, ended_at = NULL, model = ?"
                " WHERE id = ? AND COALESCE(gateway_session_id, id) = ?",
                (model, saved_id, gateway_id),
            )
            reopened = self._read_locked(saved_id) if updated.rowcount else None
            self._conn.commit()
            if reopened is not None:
                self._runs[saved_id] = reopened.run
        return reopened

    def read(self, saved_id: str) -> ReopenedSession | None:
        """Return where a conversation stands now, or None if it was deleted.

        Args:
            saved_id: The conversation.
        """
        with self._lock:
            return self._read_locked(saved_id)

    def _read_locked(self, saved_id: str) -> ReopenedSession | None:
        row = self._conn.execute(
            "SELECT runs, COALESCE(total_tokens, 0), COALESCE(total_cost_usd, 0), title,"
            " COALESCE(surface, 'api'), request_tokens FROM sessions WHERE id = ?",
            (saved_id,),
        ).fetchone()
        if row is None:
            return None
        run, total_tokens, total_cost_usd, title, surface, request_tokens = row
        return ReopenedSession(
            run, total_tokens, total_cost_usd, bool(title), surface, request_tokens
        )

    def hold(self, saved_id: str, run: int) -> Callable[[], None]:
        """Show other processes that an agent of this store has a conversation open.

        That lasts until the agent calls the result, until :meth:`release`, or until the
        process ends.

        Args:
            saved_id: The conversation.
            run: The agent's run, or 0 for an agent without a gateway session. The agent
                with the newest one is who has the conversation open.

        Returns:
            A function that ends only this hold. Another call of it does nothing.
        """
        held = ExitStack()
        held.enter_context(self._open.hold(saved_id, run))
        self._held.callback(held.close)
        return held.close

    def hold_alone(self, saved_id: str) -> AbstractContextManager[None]:
        """Keep a conversation for this process, for as long as the block runs.

        Raises:
            BlockingIOError: On entering the block, if another process has it open.
        """
        return self._open.hold(saved_id, rank=1, alone=True)  # As a gateway session.

    def release(self) -> None:
        """End what :meth:`hold` began."""
        self._held.close()

    def is_open_elsewhere(self, session_id: str, least_run: int = 0) -> bool:
        """Return whether the agent that has a conversation open is another process's.

        Args:
            session_id: The conversation, by its saved id or its gateway session's id.
            least_run: 1 to count only agents that serve a gateway session.
        """
        saved = self.find(session_id)
        return saved is not None and self._open.is_held_elsewhere(saved.saved_id, least_run)

    def read_open(self) -> set[str]:
        """Return the saved ids of the conversations that any process has open."""
        return self._open.read_held()

    def is_carried_on(self, saved_id: str, run: int | None = None) -> bool:
        """Return whether another agent has carried on a conversation of this store's agent.

        The conversation hasn't ended then, although this store's agent has (BB-1441).

        Args:
            saved_id: The conversation.
            run: The agent's run. Without it, this is about the newest agent of this store.
                Agents that share a store have to name theirs.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT runs FROM sessions WHERE id = ?", (saved_id,)
            ).fetchone()
            own = self._runs.get(saved_id) if run is None else run
            return row is not None and own is not None and row[0] > own

    def undo_end(self, saved_id: str) -> None:
        """Note that a conversation goes on, because the agent that ended it wasn't its own.

        Args:
            saved_id: The conversation.
        """
        with self._lock:
            self._conn.execute("UPDATE sessions SET ended_at = NULL WHERE id = ?", (saved_id,))
            self._conn.commit()

    def close(self, saved_id: str) -> bool:
        """Mark a conversation as closed by its client, and return whether it was open.

        Args:
            saved_id: The conversation. Its history stays readable.
        """
        now = datetime.datetime.now(datetime.UTC).isoformat()
        with self._lock:
            updated = self._conn.execute(
                "UPDATE sessions SET closed_at = ? WHERE id = ? AND closed_at IS NULL",
                (now, saved_id),
            )
            self._conn.commit()
        return updated.rowcount > 0

    def undo_close(self, saved_id: str) -> None:
        """Let a conversation be carried on again that :meth:`close` marked as closed.

        Args:
            saved_id: The conversation.
        """
        with self._lock:
            self._conn.execute("UPDATE sessions SET closed_at = NULL WHERE id = ?", (saved_id,))
            self._conn.commit()
