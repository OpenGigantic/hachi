"""Session ownership persistence mixin for the in-process gateway runtime."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from hachi.core.config import get_hachi_paths
from hachi.core.sessions import SessionStore

if TYPE_CHECKING:
    from hachi.gateway.orchestrator import AgentSession


class _OwnershipMixin:
    """Persist and look up session owner token hashes across live and cold restarts."""

    _agents: dict[str, AgentSession]
    _agents_lock: threading.Lock

    def set_session_owner(self, session_id: str, owner_token_hash: str) -> None:
        """Persist *owner_token_hash* for the live agent or an existing stored session.

        Args:
            session_id: Gateway connection ID or persisted SessionStore row ID.
            owner_token_hash: Hex-encoded SHA-256 digest of the caller bearer token.
        """
        with self._agents_lock:
            agent = self._agents.get(session_id)
        if agent is not None:
            setter = getattr(agent, "set_session_owner", None)
            if callable(setter):
                setter(owner_token_hash)
            return
        db_path = get_hachi_paths().sessions_db
        if not db_path.exists():
            return
        store = SessionStore(db_path=str(db_path))
        try:
            store.set_session_owner(session_id, owner_token_hash)
        finally:
            store.shutdown()

    def get_session_owner(self, session_id: str) -> str | None:
        """Return the persisted owner token hash for *session_id*, or None.

        Args:
            session_id: Persisted SessionStore ID or session identifier to inspect.

        Returns:
            Hex-encoded SHA-256 digest if set, or None for unowned/legacy sessions.
        """
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is not None:
            getter = getattr(agent, "query_session_owner", None)
            if callable(getter):
                owner = getter(session_id)
                return owner if isinstance(owner, str) else None
        db_path = get_hachi_paths().sessions_db
        if not db_path.exists():
            return None
        store = SessionStore(db_path=str(db_path))
        try:
            return store.get_session_owner(session_id)
        finally:
            store.shutdown()
