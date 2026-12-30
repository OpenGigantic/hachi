"""WaitConditionRegistry: arms and resolves wait conditions for durable runs.

Generalises PendingApprovalRegistry to all WaitKind values.
Each key maps to every run armed on it, and resolving a key removes it from the
armed map so a duplicate wake for the same event is ignored.
USER kind delegates to the existing PendingApprovalRegistry so current approval
behavior is preserved.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from hachi.core.runtime.state import WaitCondition

logger = logging.getLogger(__name__)


class WaitConditionRegistry:
    """Process-wide store that maps wait keys to the run_ids waiting on them.

    Thread-safe. Resolving a key wakes every run armed on it once and removes
    the key from the armed map, so a double wake (for example two event
    deliveries for the same pattern) is silently dropped after the first.
    Arming the key again later starts a new wait.

    Note: USER kind uses the standard PendingApprovalRegistry pathway; this
    registry records the mapping so the gateway /runs/{id}/wake endpoint can also
    resolve USER waits without duplicating approval machinery.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # key -> run_ids in the order they were armed
        self._armed: dict[str, list[str]] = {}
        # run_id -> WaitCondition (for re-arm on restart)
        self._conditions: dict[str, WaitCondition] = {}

    def arm(self, run_id: str, wait: WaitCondition) -> None:
        """Record that *run_id* is waiting on *wait*.

        For EVENT waits, the key is the event pattern.  For TIME waits, it is the
        ISO-8601 timestamp.  For USER waits, it is the approval request_id.
        """
        with self._lock:
            run_ids = self._armed.setdefault(wait.key, [])
            if run_id not in run_ids:
                run_ids.append(run_id)
            self._conditions[run_id] = wait

    def resolve(self, key: str, result: dict[str, Any]) -> str | None:
        """Wake every run armed on *key* and return the first run_id.

        Idempotent: returns None if the key is not armed.

        Args:
            key:    The event pattern / approval id / ISO timestamp that fired.
            result: The payload to inject into the resumed run.

        Returns:
            The first run_id to wake, or ``None`` if no run is armed on this key.
        """
        run_ids = self.resolve_all(key, result)
        return run_ids[0] if run_ids else None

    def resolve_all(self, key: str, result: dict[str, Any]) -> list[str]:
        """Wake every run armed on *key* and return their run_ids.

        Idempotent: returns an empty list if the key is not armed.

        Args:
            key:    The event pattern / approval id / ISO timestamp that fired.
            result: The payload to inject into the resumed runs.

        Returns:
            The run_ids to wake, in the order they were armed.
        """
        with self._lock:
            run_ids = self._armed.pop(key, [])
            if not run_ids:
                return []
            for run_id in run_ids:
                self._conditions.pop(run_id, None)
            return list(run_ids)

    def disarm(self, run_id: str) -> None:
        """Remove the wait condition for *run_id*, leaving other runs armed on its key."""
        with self._lock:
            wait = self._conditions.pop(run_id, None)
            if wait is None:
                return
            run_ids = self._armed.get(wait.key)
            if run_ids is None:
                return
            if run_id in run_ids:
                run_ids.remove(run_id)
            if not run_ids:
                del self._armed[wait.key]

    def list_armed(self) -> list[tuple[str, str]]:
        """Return ``[(key, run_id), ...]`` for all currently armed waits."""
        with self._lock:
            return [(key, run_id) for key, run_ids in self._armed.items() for run_id in run_ids]

    def get_condition(self, run_id: str) -> WaitCondition | None:
        """Return the WaitCondition for *run_id* if armed, else None."""
        with self._lock:
            return self._conditions.get(run_id)


# Process-wide singleton
_registry: WaitConditionRegistry | None = None
_registry_lock = threading.Lock()


def get_wait_registry() -> WaitConditionRegistry:
    """Return the process-wide :class:`WaitConditionRegistry` singleton."""
    global _registry
    if _registry is None:
        with _registry_lock:
            if _registry is None:
                _registry = WaitConditionRegistry()
    return _registry
