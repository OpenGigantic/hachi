"""Save what a session has spent, for its own total and for the daily ledger."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.llm._cost import today_utc_str

if TYPE_CHECKING:
    from hachi.core.llm._cost import CostSnapshot, CostTracker
    from hachi.core.sessions import SessionStore


def record_session_spend(
    tracker: CostTracker, store: SessionStore, session_id: str
) -> CostSnapshot:
    """Save the session's totals, and add what is new to today's ledger.

    A session calls this after each turn and after its title, which can finish at the same
    time. The ledger gets each dollar once (BB-368).

    Args:
        tracker: The session's cost tracker.
        store: The database that holds the sessions and the ledger.
        session_id: The session to update.

    Returns:
        The totals that were saved.
    """
    spent = tracker.snapshot()
    store.record_session_cost(session_id, spent.total_tokens, spent.estimated_cost_usd)
    tracker.spend_scope.record_new_spend(
        lambda: tracker.snapshot().estimated_cost_usd,
        # BB-56: key on UTC, as the daily cap's read side does, not the host's local date.
        lambda usd: store.record_daily_cost(today_utc_str(), usd),
    )
    return spent
