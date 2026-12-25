"""Gateway session idle eviction, key-creation serialization, and in-flight idempotency (BB-364)."""

from __future__ import annotations

import contextlib
import threading
import time
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

DEFAULT_IDLE_SESSION_TTL_SECONDS: float = 3600.0


class _IdempotencyStore(Protocol):
    """Minimal SessionStore protocol used by ``InFlightIdempotencyGate``."""

    def get_idempotent_response(self, session_id: str, key: str) -> dict[str, Any] | None: ...
    def save_idempotent_response(
        self, session_id: str, key: str, response: dict[str, Any]
    ) -> None: ...


class _KeyLock:
    """Reference-counted lock entry for one session key."""

    __slots__ = ("lock", "refs")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.refs = 0


class SessionLifecycleState:
    """Track per-session activity timestamps, active turns, and per-key creation locks."""

    def __init__(self, idle_ttl_seconds: float = DEFAULT_IDLE_SESSION_TTL_SECONDS) -> None:
        self._lock = threading.Lock()
        self.idle_ttl_seconds: float = max(0.0, float(idle_ttl_seconds))
        self._last_active: dict[str, float] = {}
        self._active_turns: dict[str, int] = {}
        self._key_locks: dict[str, _KeyLock] = {}

    def touch(self, session_id: str) -> None:
        """Record current monotonic timestamp for *session_id*."""
        with self._lock:
            self._last_active[session_id] = time.monotonic()

    def forget(self, session_id: str) -> None:
        """Remove tracking state when *session_id* is closed."""
        with self._lock:
            self._last_active.pop(session_id, None)
            self._active_turns.pop(session_id, None)

    @contextlib.contextmanager
    def track_turn(self, session_id: str) -> Iterator[None]:
        """Mark *session_id* as busy for the duration of a turn so it is never evicted."""
        with self._lock:
            self._last_active[session_id] = time.monotonic()
            self._active_turns[session_id] = self._active_turns.get(session_id, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                remaining = self._active_turns.get(session_id, 1) - 1
                if remaining <= 0:
                    self._active_turns.pop(session_id, None)
                else:
                    self._active_turns[session_id] = remaining
                self._last_active[session_id] = time.monotonic()

    @contextlib.contextmanager
    def key_lock(self, session_key: str) -> Iterator[None]:
        """Serialize ``get_or_create_session`` for *session_key* without retaining locks."""
        with self._lock:
            entry = self._key_locks.get(session_key)
            if entry is None:
                entry = _KeyLock()
                self._key_locks[session_key] = entry
            entry.refs += 1
        entry.lock.acquire()
        try:
            yield
        finally:
            entry.lock.release()
            with self._lock:
                entry.refs -= 1
                if entry.refs == 0 and self._key_locks.get(session_key) is entry:
                    del self._key_locks[session_key]

    def pop_expired_idle_sessions(
        self,
        connections: dict[str, dict[str, Any]],
        api_sessions: dict[str, str],
    ) -> list[str]:
        """Remove idle sessions older than ``idle_ttl_seconds`` (caller holds connections lock)."""
        if self.idle_ttl_seconds <= 0:
            return []
        cutoff = time.monotonic() - self.idle_ttl_seconds
        with self._lock:
            expired = [
                sid
                for sid in list(connections)
                if self._active_turns.get(sid, 0) <= 0
                and self._last_active.get(sid, cutoff + 1.0) <= cutoff
            ]
            for sid in expired:
                connections.pop(sid, None)
                self._last_active.pop(sid, None)
        if expired:
            expired_set = set(expired)
            for key in [k for k, v in api_sessions.items() if v in expired_set]:
                del api_sessions[key]
        return expired

    def finish_eviction(
        self,
        evicted: list[str],
        on_disconnect: Callable[[str], None] | None,
        evict_owner: Callable[[str], None],
    ) -> None:
        """Invoke disconnect and owner-eviction callbacks outside the connections lock."""
        for stale_sid in evicted:
            if on_disconnect is not None:
                on_disconnect(stale_sid)
            evict_owner(stale_sid)

    def ensure_rehydrated(
        self,
        connections: dict[str, dict[str, Any]],
        session_id: str,
        *,
        connected_at: str,
        owner_token_hash: str | None,
    ) -> None:
        """Insert a cold-start rehydrated session into *connections* if absent (BB-369)."""
        if session_id not in connections:
            connections[session_id] = {
                "client_id": f"rehydrated:{session_id}",
                "surface": "resume",
                "capabilities": [],
                "connected_at": connected_at,
                "owner_token_hash": owner_token_hash,
            }
        self.touch(session_id)


class _InFlightSlot:
    """Synchronization slot for one in-flight idempotent request."""

    __slots__ = ("done", "response")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.response: dict[str, Any] | None = None


class InFlightIdempotencyGate:
    """Coalesce concurrent retries carrying the same ``(session_id, Idempotency-Key)``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: dict[tuple[str, str], _InFlightSlot] = {}

    def run_once(
        self,
        session_id: str,
        idem_key: str,
        store: _IdempotencyStore | None,
        compute: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        """Execute *compute* once per ``(session_id, idem_key)``, coalescing concurrent callers."""
        if not idem_key:
            return compute()
        key = (session_id, idem_key)
        while True:
            if store is not None:
                prior = store.get_idempotent_response(session_id, idem_key)
                if prior is not None:
                    return prior
            with self._lock:
                existing = self._slots.get(key)
                if existing is None:
                    slot = _InFlightSlot()
                    self._slots[key] = slot
                    is_leader = True
                else:
                    slot = existing
                    is_leader = False
            if not is_leader:
                slot.done.wait()
                if slot.response is not None:
                    return dict(slot.response)
                continue
            try:
                result = compute()
                if store is not None:
                    store.save_idempotent_response(session_id, idem_key, result)
                slot.response = dict(result)
                return result
            finally:
                with self._lock:
                    self._slots.pop(key, None)
                slot.done.set()
