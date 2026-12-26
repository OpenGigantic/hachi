"""Close what a session holds, without what it shares with the other sessions of the process."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager

    from hachi.core.runtime.store import RunStateStore

logger = logging.getLogger(__name__)


def close_optional(resource: object, method: str, label: str) -> None:
    """Invoke *method* on *resource* if present, logging best-effort errors."""
    fn = getattr(resource, method, None)
    if callable(fn):
        try:
            fn()
        except (sqlite3.Error, OSError, RuntimeError):
            logger.debug("shutdown: %s failed", label, exc_info=True)


def open_run_state_store() -> AbstractContextManager[RunStateStore]:
    """Open a ``RunStateStore`` that auto-closes when owned (not a test mock factory)."""
    from hachi.core.runtime.store import RunStateStore

    store = RunStateStore()
    if isinstance(RunStateStore, type):
        return contextlib.closing(store)
    return contextlib.nullcontext(store)


def shutdown_session_resources(
    session: object, *, emit_mcp_shutdown: Callable[[int], None]
) -> bool:
    """Close session-owned SessionStore, JobQueue, and MCPManager (skipping shared ones).

    A queue whose job still runs stays open for it.

    Returns:
        Whether the conversation has ended, and no other agent carries it on.
    """
    has_ended = True
    session_store = getattr(session, "_session_store", None)
    session_id = getattr(session, "_session_id", None)
    if session_store is not None and session_id:
        try:
            has_ended = session_store.end_session(session_id, getattr(session, "_run", None))
            if getattr(session, "_owns_session_store", True):
                session_store.shutdown()
        except (sqlite3.Error, OSError, RuntimeError):
            logger.warning(
                "shutdown: failed to end/shutdown session store for %s",
                session_id,
                exc_info=True,
            )
        # The store can stay open, but this agent no longer has the conversation.
        close_optional(session, "_release_conversation", "conversation release")
        close_optional(session, "_stop_job_events", "events of the session's jobs")

    worker = getattr(session, "_resident_worker", None)
    is_busy = worker is not None and worker.is_running
    if getattr(session, "_owns_job_queue", True) and not is_busy:
        close_optional(getattr(session, "_job_queue", None), "shutdown", "session job_queue")

    if getattr(session, "_owns_mcp_manager", True):
        mcp = getattr(session, "mcp_manager", None)
        if mcp is not None:
            if has_ended:
                emit_mcp_shutdown(int(getattr(mcp, "server_count", 0)))
            mcp.shutdown()
    return has_ended
