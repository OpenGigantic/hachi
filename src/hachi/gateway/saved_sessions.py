"""Carry on a saved conversation when a client uses its id again.

The gateway keeps its live sessions in memory, so after a restart it has none. A message
for a saved conversation starts an agent that goes on with it (BB-353), if the caller is
its owner. To every other caller the gateway answers as if the id didn't exist.
"""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Protocol

from hachi.gateway.control_plane import GatewayProtocolError, GatewayUnavailableError

if TYPE_CHECKING:
    from hachi.core.sessions import SavedSession
    from hachi.gateway.control_plane import GatewayControlPlane, GatewayEvent
    from hachi.gateway.schemas.sessions import ConversationMatch
    from hachi.gateway.session_view import SessionFilter


class SavedSessionRuntime(Protocol):
    """What the runtime behind the gateway does with saved conversations."""

    def find_saved_session(self, session_id: str) -> SavedSession | None:
        """Return the conversation that a gateway id or a saved id names, or None."""

    def resume_saved_session(self, saved: SavedSession) -> object | None:
        """Return the agent of *saved*, started if there is none, or None if that failed."""

    def mark_session_closed(self, saved_id: str) -> bool:
        """Mark a conversation as closed, and return whether it was open."""

    def undo_session_close(self, saved_id: str) -> None:
        """Let a conversation be carried on again, because it couldn't be deleted."""

    def unsaved_turn_events(self, gateway_id: str) -> list[GatewayEvent]:
        """Return the events of the last turn if it runs now or failed, so it isn't saved."""

    def search_saved_sessions(
        self, query: str, limit: int, may_see: SessionFilter
    ) -> list[ConversationMatch]:
        """Return the conversations that mention a text."""


def unknown_session(session_id: str) -> GatewayProtocolError:
    """Return the error for an id that names no session the caller may use."""
    return GatewayProtocolError(f"Unknown session_id '{session_id}'", code="unknown_session")


class SavedSessions:
    """Finds, resumes, and closes the saved conversations of one gateway."""

    def __init__(self, plane: GatewayControlPlane, runtime: SavedSessionRuntime) -> None:
        """Create the access to the saved conversations.

        Args:
            plane: The control plane, which holds the live sessions.
            runtime: Reads the session store and starts agents.
        """
        self._plane = plane
        self._runtime = runtime
        self._opening: set[str] = set()  # Guarded by the control plane's connections lock.

    def is_live(self, session_id: str) -> bool:
        """Return whether *session_id* is the gateway id of a live session."""
        with self._plane._connections_lock:
            return session_id in self._plane._connections

    def find(self, session_id: str, caller_hash: str | None) -> SavedSession | None:
        """Return the conversation that *session_id* names, if the caller may carry it on.

        Args:
            session_id: A gateway id or a saved id.
            caller_hash: The digest of the caller's token, or None when the gateway uses
                no authentication, which lets every caller use every session.
        """
        saved = self._runtime.find_saved_session(session_id)
        if saved is None or caller_hash is None:
            return saved
        owner = saved.owner_token_hash
        return saved if owner and secrets.compare_digest(owner, caller_hash) else None

    def unsaved_turn_events(self, gateway_id: str) -> list[GatewayEvent]:
        """Return the events of the last turn if it runs now or failed, so it isn't saved."""
        return self._runtime.unsaved_turn_events(gateway_id)

    def search(self, query: str, limit: int, may_see: SessionFilter) -> list[ConversationMatch]:
        """Return the conversations that mention a text, if the caller may see them."""
        return self._runtime.search_saved_sessions(query, limit, may_see)

    def message_target(self, session_id: str, caller_hash: str | None) -> str:
        """Return the id of the session that a message for *session_id* goes to.

        That is the gateway id of a conversation that is live or can be resumed, and
        *session_id* itself otherwise.

        Raises:
            GatewayProtocolError: If the id names another caller's conversation. The answer
                is the one for an unknown id, so nobody can find out which ids exist.
        """
        if self.is_live(session_id):
            return session_id
        saved = self.find(session_id, caller_hash)
        if saved is not None:
            return session_id if saved.is_closed else saved.gateway_id
        foreign = self._runtime.find_saved_session(session_id)
        if foreign is not None and foreign.owner_token_hash is not None:
            raise unknown_session(session_id)
        return session_id

    def resume(self, gateway_id: str, caller_hash: str | None) -> None:
        """Start the agent of a saved conversation, unless it is live or can't be resumed.

        Requests that arrive together share one agent.

        Args:
            gateway_id: The id from :meth:`message_target`.
            caller_hash: The digest of the caller's token, or None without authentication.

        Raises:
            GatewayProtocolError: If the gateway has no room for another session, or a
                client closed this one in the meantime.
            GatewayUnavailableError: If the agent could not be started.
        """
        if self.is_live(gateway_id):
            return
        saved = self.find(gateway_id, caller_hash)
        if saved is None or saved.is_closed:
            return
        with self._opened(gateway_id):
            started = self._runtime.resume_saved_session(saved) is not None
            if started:
                self._connect(saved)
        # A client can close the session while its agent starts. It marks the session first
        # and then looks for the agent, so one of the two always sees the other.
        current = self._runtime.find_saved_session(gateway_id)
        if current is None or current.is_closed or current.saved_id != saved.saved_id:
            self._discard(gateway_id, current)
            raise unknown_session(gateway_id)
        if not started:
            raise GatewayUnavailableError("The session could not be resumed. Try again.")

    def close(self, session_id: str) -> dict[str, object]:
        """Close a session for good, and delete its history if *session_id* is its saved id.

        Args:
            session_id: A gateway id or a saved id that the caller may use.

        Raises:
            GatewayProtocolError: If there is no such session, or it was closed before.
            GatewayUnavailableError: If the history couldn't be deleted. An open conversation
                can still be carried on then.
        """
        saved = self._runtime.find_saved_session(session_id)
        if saved is None:
            return self._plane.close_session(session_id)
        try:
            was_open = self._runtime.mark_session_closed(saved.saved_id)
        except (sqlite3.Error, OSError) as exc:
            raise GatewayUnavailableError(f"The conversation wasn't closed: {exc}") from exc
        was_live = self.is_live(saved.gateway_id)
        if was_live:
            self._plane.close_session(saved.gateway_id)
        if session_id == saved.saved_id:
            self._delete(saved, was_open=was_open)
        elif not (was_live or was_open):
            raise GatewayProtocolError("Unknown session_id")
        return {"session_id": session_id, "closed": True}

    def _delete(self, saved: SavedSession, *, was_open: bool) -> None:
        """Delete the history, unless the end of the agent did, and undo the closing if it fails."""
        if self._runtime.find_saved_session(saved.saved_id) is None:
            return
        try:
            self._plane.close_session(saved.saved_id)
        except GatewayUnavailableError:
            if was_open:
                self._runtime.undo_session_close(saved.saved_id)
            raise

    @contextmanager
    def _opened(self, gateway_id: str) -> Iterator[None]:
        """Keep a place for a session while its agent starts."""
        plane = self._plane
        with plane._connections_lock:
            taken = plane._connections.keys() | self._opening
            if gateway_id not in taken and len(taken) >= plane._max_active_sessions:
                raise GatewayProtocolError(
                    f"Maximum active sessions reached ({plane._max_active_sessions})."
                )
            self._opening.add(gateway_id)
        try:
            yield
        finally:
            with plane._connections_lock:
                self._opening.discard(gateway_id)

    def _connect(self, saved: SavedSession) -> None:
        """Make the session live again, with its saved owner."""
        with self._plane._connections_lock:
            self._plane._connections.setdefault(
                saved.gateway_id, {"owner_token_hash": saved.owner_token_hash}
            )

    def _discard(self, gateway_id: str, current: SavedSession | None) -> None:
        """Stop an agent whose session was closed or deleted while it started."""
        if current is not None:  # A deleted session's agent has started a new conversation.
            self._runtime.mark_session_closed(current.saved_id)
        if self.is_live(gateway_id):
            self._plane.close_session(gateway_id)
