"""Save what a session has spent, for its own total and for the daily ledger."""

from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING

from hachi.core.llm._cost import today_utc_str

if TYPE_CHECKING:
    from hachi.core.llm._cost import CostSnapshot, CostTracker
    from hachi.core.sessions import SessionStore

logger = logging.getLogger(__name__)


def record_session_spend(
    tracker: CostTracker, store: SessionStore, session_id: str
) -> CostSnapshot:
    """Save the session's totals, and add what is new to today's ledger.

    This runs after each call, and the calls of a turn, its sub-agents, and a title can end
    at the same time. The ledger gets each dollar once (BB-1423).

    Args:
        tracker: The session's cost tracker.
        store: The database that holds the sessions and the ledger.
        session_id: The session to update.

    Returns:
        What the session's agent has spent.
    """
    scope = tracker.spend_scope
    scope.session_id = session_id
    with scope.saving:  # An older total must not replace a newer one.
        spent = tracker.snapshot()
        store.record_session_cost(
            session_id,
            scope.earlier_tokens + spent.total_tokens,
            scope.earlier_usd + spent.estimated_cost_usd,
            scope.fresh_since_request(spent),
        )
        scope.record_new_spend(
            lambda: spent.estimated_cost_usd,
            # BB-56: key on UTC, as the daily cap's read side does, not the host's local date.
            lambda usd: store.record_daily_cost(today_utc_str(), usd),
        )
    return spent


def save_each_call(tracker: CostTracker, store: SessionStore, session_id: str) -> None:
    """Save what the session spends whenever one of its calls ends (BB-670).

    The daily cap reads the ledger, so other sessions count a turn that is still running.

    Args:
        tracker: The session's cost tracker, which its sub-agents share.
        store: The session's database.
        session_id: The session that pays.
    """

    def _save() -> None:
        try:
            record_session_spend(tracker, store, session_id)
        except sqlite3.ProgrammingError:  # The session is over, and its database is closed.
            record_late_spend(tracker)
        except sqlite3.Error:
            logger.warning(
                "Could not save what a call cost. The next call tries again.", exc_info=True
            )

    tracker.spend_scope.save = _save


def record_late_spend(tracker: CostTracker) -> None:
    """Save what a sub-agent spent after its session stopped waiting for it (BB-1436).

    The session's turn can be over by then, and the session can have closed its database,
    so this opens the database again. A session that hasn't finished a turn yet saves the
    amount itself when the turn ends.
    """
    from hachi.core.sessions import SessionStore

    session_id = tracker.spend_scope.session_id
    if session_id is None:
        return
    try:
        store = SessionStore()
        try:
            record_session_spend(tracker, store, session_id)
        finally:
            store.shutdown()  # BB-42
    except sqlite3.Error:
        logger.warning("Could not save what a sub-agent spent after its turn", exc_info=True)


def record_last_spend(
    tracker: CostTracker | None, store: SessionStore | None, session_id: str | None
) -> None:
    """Save what a tool spent after the last turn, when its session ends (BB-1436).

    Without new spend nothing is written, because an agent that was replaced still has the
    totals from before the session's later turns.
    """
    if tracker is None or store is None or not session_id:
        return
    if not tracker.spend_scope.has_new_spend(tracker.snapshot().estimated_cost_usd):
        return
    try:
        record_session_spend(tracker, store, session_id)
    except sqlite3.Error:
        logger.warning("Could not save what was spent after the last turn", exc_info=True)
