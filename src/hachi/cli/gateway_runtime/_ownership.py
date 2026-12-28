"""Whose sessions the saved ones are, and the connection that the gateway reads them with."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar

from hachi.core.sessions import SessionStore

if TYPE_CHECKING:
    from pathlib import Path

    from hachi.gateway.orchestrator import AgentSession

_T = TypeVar("_T")


class SavedChats:
    """Reads and changes saved sessions for requests that belong to no single chat.

    The connection of a chat's agent closes when the agent ends, which can be in the middle of
    a request that has nothing to do with that chat (BB-723). This one stays open until the
    gateway stops.
    """

    def __init__(self, find_path: Callable[[], Path]) -> None:
        """Create it. It opens no file until it is used.

        Args:
            find_path: Returns the path of the database.
        """
        self._find_path = find_path
        self._lock = threading.Lock()
        self._store: SessionStore | None = None
        self._file: tuple[int, int] | None = None

    def use(
        self, read: Callable[[SessionStore], _T], *, create_if_missing: bool = True
    ) -> _T | None:
        """Return what *read* returns for the session store.

        Args:
            read: Gets the store. It can also change sessions.
            create_if_missing: Whether to create a database if there is none.

        Returns:
            The result, or None if there is no database and none was created.
        """
        with self._lock:
            path = self._find_path()
            file = _identify(path)
            if file is None and not create_if_missing:
                return None
            if self._store is None or file != self._file:  # `hachi restore` replaces it (BB-733).
                self._close()
                self._store = SessionStore(db_path=str(path))
                self._file = _identify(path)
            store = self._store
        return read(store)

    def close(self) -> None:
        """Close the connection. The next use opens it again."""
        with self._lock:
            self._close()

    def _close(self) -> None:
        if self._store is not None:
            self._store.shutdown()
            self._store = None


def _identify(path: Path) -> tuple[int, int] | None:
    """Return what tells a file from another one with the same path, or None if there is none."""
    try:
        found = path.stat()
    except FileNotFoundError:
        return None
    return found.st_dev, found.st_ino


class _OwnershipMixin:
    """Persist and look up session owner token hashes across live and cold restarts."""

    _agents: dict[str, AgentSession]
    _agents_lock: threading.Lock

    if TYPE_CHECKING:

        def _with_session_store(
            self, fn: Callable[[SessionStore], _T], *, create_if_missing: bool = True
        ) -> _T | None: ...

    def set_session_owner(self, session_id: str, owner_token_hash: str) -> str | None:
        """Persist *owner_token_hash* for a stored session, which can be at rest already (BB-724).

        Args:
            session_id: Gateway connection ID or persisted SessionStore row ID.
            owner_token_hash: Hex-encoded SHA-256 digest of the caller bearer token.

        Returns:
            The persisted SessionStore ID when stamped, else None.
        """

        def _write(store: SessionStore) -> str | None:
            saved = store.links.find(session_id)
            if saved is None:
                return None
            store.set_session_owner(saved.saved_id, owner_token_hash)
            return saved.saved_id

        saved_id = self._with_session_store(_write, create_if_missing=False)
        if saved_id is not None:
            return saved_id
        with self._agents_lock:
            agent = self._agents.get(session_id)
        save_owner = getattr(agent, "set_session_owner", None)
        return save_owner(owner_token_hash) if callable(save_owner) else None

    def get_session_owner(self, session_id: str) -> str | None:
        """Return the persisted owner token hash for *session_id*, or None.

        Args:
            session_id: Persisted SessionStore ID or session identifier to inspect.

        Returns:
            Hex-encoded SHA-256 digest if set, or None for unowned/legacy sessions.
        """
        return self._with_session_store(
            lambda store: store.get_session_owner(session_id),
            create_if_missing=False,
        )

    def get_all_session_owners(self) -> dict[str, str]:
        """Return all persisted ``{session_id: owner_token_hash}`` mappings in one query."""
        owners = self._with_session_store(
            lambda store: store.get_all_session_owners(),
            create_if_missing=False,
        )
        return owners if owners is not None else {}
