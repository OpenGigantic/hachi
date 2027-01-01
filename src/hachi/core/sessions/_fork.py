"""Clone a saved session's history up to a chosen turn into a new session."""

from __future__ import annotations

import datetime
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from hachi.core.sessions._store import SessionStore

_MAX_TITLE_CHARS = 80


class SessionForkError(HachiError):
    """Raised when a session or target turn cannot be forked."""

    def __init__(
        self, message: str, *, code: Literal["session_not_found", "turn_not_found"]
    ) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ForkedSession:
    """Metadata describing a newly forked conversation.

    Attributes:
        session_id: Saved id of the new forked session.
        source_session_id: Saved id of the original session that was forked.
        title: Title assigned to the forked session.
        message_count: Number of rows copied into the forked session.
        turn_count: Number of user turns copied into the forked session.
    """

    session_id: str
    source_session_id: str
    title: str
    message_count: int
    turn_count: int


def _derive_fork_title(source_title: str | None, explicit_title: str | None) -> str:
    """Build a concise title for a forked session."""
    if explicit_title and explicit_title.strip():
        return explicit_title.strip()[:_MAX_TITLE_CHARS]
    base = (source_title or "").strip().removeprefix("Fork:").strip() or "Conversation"
    return f"Fork: {base}"[:_MAX_TITLE_CHARS]


def fork_session(
    store: SessionStore,
    source_session_id: str,
    *,
    up_to_turn_id: str | None = None,
    owner_token_hash: str | None = None,
    title: str | None = None,
) -> ForkedSession:
    """Fork a persisted conversation into a new independent session.

    Copies messages (plus their turn ids and origin metadata) from ``source_session_id``
    up to and including ``up_to_turn_id`` (or the full transcript when ``up_to_turn_id`` is
    omitted) inside one SQLite transaction. The source session is never modified.

    Args:
        store: The backing session store.
        source_session_id: Saved id of the session to fork.
        up_to_turn_id: Optional turn id whose messages form the final turn of the fork.
        owner_token_hash: Optional caller token hash to stamp on the forked session.
        title: Optional explicit title override for the forked session.

    Returns:
        A :class:`ForkedSession` describing the created session.

    Raises:
        SessionForkError: If the source session or requested turn does not exist.
    """
    with store._lock:
        store._flush_locked()
        conn = store._conn
        source = conn.execute(
            "SELECT id, model, title, owner_token_hash, surface FROM sessions WHERE id = ?",
            (source_session_id,),
        ).fetchone()
        if source is None:
            raise SessionForkError(
                f"Session {source_session_id!r} not found", code="session_not_found"
            )

        cutoff_id: int | None = None
        if up_to_turn_id is not None:
            row = conn.execute(
                "SELECT MAX(m.id) AS cutoff FROM messages AS m "
                "JOIN message_turns AS mt ON mt.id = m.id "
                "WHERE m.session_id = ? AND mt.turn_id = ?",
                (source_session_id, up_to_turn_id),
            ).fetchone()
            cutoff_id = (
                int(row["cutoff"]) if row is not None and row["cutoff"] is not None else None
            )
            if cutoff_id is None:
                raise SessionForkError(
                    f"Turn {up_to_turn_id!r} not found in session {source_session_id!r}",
                    code="turn_not_found",
                )

        if cutoff_id is not None:
            rows = conn.execute(
                "SELECT m.role, m.content, m.tool_name, m.timestamp, m.model, "
                "mt.turn_id, o.from_user, o.holds_outside_text, o.tools "
                "FROM messages AS m "
                "LEFT JOIN message_turns AS mt ON mt.id = m.id "
                "LEFT JOIN turn_origin AS o ON o.message_id = m.id "
                "WHERE m.session_id = ? AND m.id <= ? ORDER BY m.id ASC",
                (source_session_id, cutoff_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT m.role, m.content, m.tool_name, m.timestamp, m.model, "
                "mt.turn_id, o.from_user, o.holds_outside_text, o.tools "
                "FROM messages AS m "
                "LEFT JOIN message_turns AS mt ON mt.id = m.id "
                "LEFT JOIN turn_origin AS o ON o.message_id = m.id "
                "WHERE m.session_id = ? ORDER BY m.id ASC",
                (source_session_id,),
            ).fetchall()

        new_session_id = uuid.uuid4().hex[:16]
        now = datetime.datetime.now(datetime.UTC).isoformat()
        new_title = _derive_fork_title(source["title"], title)
        resolved_owner = (
            owner_token_hash if owner_token_hash is not None else source["owner_token_hash"]
        )
        turn_count = sum(1 for item in rows if item["role"] == "user")

        with conn:
            conn.execute(
                "INSERT INTO sessions ("
                "id, started_at, ended_at, model, total_turns, title, "
                "total_tokens, total_cost_usd, owner_token_hash, "
                "gateway_session_id, closed_at, runs, surface, request_tokens"
                ") VALUES (?, ?, NULL, ?, ?, ?, 0, 0.0, ?, NULL, NULL, 0, ?, 0)",
                (
                    new_session_id,
                    now,
                    source["model"] or "unknown",
                    turn_count,
                    new_title,
                    resolved_owner,
                    source["surface"],
                ),
            )
            for item in rows:
                cursor = conn.execute(
                    "INSERT INTO messages "
                    "(session_id, role, content, tool_name, timestamp, model) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        new_session_id,
                        item["role"],
                        item["content"],
                        item["tool_name"],
                        item["timestamp"],
                        item["model"],
                    ),
                )
                new_msg_id = cursor.lastrowid
                if new_msg_id is None:
                    continue
                if item["turn_id"] is not None:
                    conn.execute(
                        "INSERT INTO message_turns (id, turn_id) VALUES (?, ?)",
                        (new_msg_id, item["turn_id"]),
                    )
                if item["from_user"] is not None:
                    conn.execute(
                        "UPDATE turn_origin SET from_user = ?, holds_outside_text = ?, tools = ? "
                        "WHERE message_id = ?",
                        (
                            item["from_user"],
                            item["holds_outside_text"],
                            item["tools"],
                            new_msg_id,
                        ),
                    )

    return ForkedSession(
        session_id=new_session_id,
        source_session_id=source_session_id,
        title=new_title,
        message_count=len(rows),
        turn_count=turn_count,
    )
