"""Persistence helpers for gateway session ownership."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol


class SessionOwnerStore(Protocol):
    """Minimal SessionStore protocol needed for durable session ownership."""

    def set_session_owner(self, session_id: str, owner_token_hash: str) -> None:
        """Persist the owner token hash for a session."""

    def get_session_owner(self, session_id: str) -> str | None:
        """Return the persisted owner token hash for a session, or None."""


@dataclass(frozen=True)
class OwnerAccess:
    """Resolved write and read callbacks for session ownership checks."""

    writer: Callable[[str, str], None] | None = None
    reader: Callable[[str], str | None] | None = None

    def write(self, session_id: str, owner_token_hash: str) -> None:
        """Persist the owner hash when a backing writer is attached."""
        if self.writer is not None:
            self.writer(session_id, owner_token_hash)

    def read(self, session_id: str, record: dict[str, Any] | None) -> str | None:
        """Return the in-memory owner hash or fall back to the durable reader."""
        owner = record.get("owner_token_hash") if record is not None else None
        if isinstance(owner, str):
            return owner
        if self.reader is None:
            return None
        return self.reader(session_id)


def build_owner_access(
    set_handler: Callable[[str, str], None] | None,
    get_handler: Callable[[str], str | None] | None,
    session_store: SessionOwnerStore | None,
) -> OwnerAccess:
    """Construct an :class:`OwnerAccess` from explicit callbacks or a SessionStore.

    Args:
        set_handler: Optional runtime callback that persists owner hashes.
        get_handler: Optional runtime callback that looks up owner hashes.
        session_store: Optional SessionStore fallback when callbacks are unset.

    Returns:
        Frozen :class:`OwnerAccess` instance.
    """
    writer = set_handler
    reader = get_handler
    if session_store is not None:
        if writer is None:
            writer = session_store.set_session_owner
        if reader is None:
            reader = session_store.get_session_owner
    return OwnerAccess(writer=writer, reader=reader)
