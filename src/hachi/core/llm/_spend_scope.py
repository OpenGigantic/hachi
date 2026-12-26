"""The spending state that a session's loop shares with its sub-agents' loops.

It travels with the session's cost tracker, which every sub-agent already receives, so a
limit kept here can't be left out of a delegated task (BB-69, BB-1348).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.llm._cost import CostSnapshot, _PricingProvider

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DailyBudget:
    """The daily cost cap, and where to read what has been spent today.

    Attributes:
        limit_usd: The cap in USD.
        read_ledger: Returns today's spend from the ledger that every session writes to.
        read_recorded: Returns how much of this session's cost the ledger already holds.
    """

    limit_usd: float
    read_ledger: Callable[[], float]
    read_recorded: Callable[[], float]

    def spent_usd(self, session_cost_usd: float) -> float:
        """Return what has been spent today, in every session and every process.

        A session writes to the ledger when a call ends. What it couldn't write yet is added
        here. If the ledger can't be read, only that cost counts, because a database
        problem shouldn't stop every turn.

        Args:
            session_cost_usd: This session's total cost so far.
        """
        unrecorded = max(0.0, session_cost_usd - self.read_recorded())
        try:
            return self.read_ledger() + unrecorded
        except sqlite3.Error:
            logger.warning(
                "Could not read today's spend, so the daily cap counts only this session",
                exc_info=True,
            )
            return unrecorded


class SpendScope:
    """What every loop on one cost tracker needs to know to enforce the session's caps."""

    def __init__(self, registry: _PricingProvider | None = None) -> None:
        """Create the scope for one session.

        Args:
            registry: The model registry that prices the session's calls, if it has one.
        """
        self.registry = registry
        self.daily_budget: DailyBudget | None = None
        self.recorded_usd = 0.0  # how much of the session's cost the daily ledger holds
        self.session_id: str | None = None  # known once the session has saved its spend
        # What the session's conversation had used before, when the caps don't count it.
        self.earlier_tokens = 0
        self.earlier_usd = 0.0
        self._turn_start: CostSnapshot | None = None
        # The session's fresh tokens when a person last asked for something.
        self._fresh_at_request = 0
        self._shown_warnings: set[str] = set()
        # Saves what the session has spent. A session with a database sets it.
        self.save: Callable[[], None] | None = None
        # Held while the ledger and ``recorded_usd`` change, so that a reader who holds it
        # doesn't count a call that is being saved twice, or not at all.
        self.saving = threading.RLock()

    def save_call(self) -> None:
        """Save what the session has spent, now that a call has ended.

        The daily cap of every other session, also in another process, then counts it.
        """
        if self.save is not None:
            self.save()

    def begin_turn(self, spent: CostSnapshot, *, is_asked: bool = True) -> CostSnapshot:
        """Start a session turn at *spent*, and return it.

        Only the session's own loop calls this, before the first model call of a turn, and
        a session runs one turn at a time. Every loop copies the value when it starts, so a
        sub-agent that is still running when the next turn starts keeps its own turn's
        start, and its spending counts toward both turns.

        Args:
            spent: What the session has used so far.
            is_asked: Whether a person asked for this turn. A task that carries on by itself
                doesn't start the count for the safety ceiling again (BB-706).
        """
        self._turn_start = spent
        if is_asked:
            self._fresh_at_request = _count_fresh(spent)
        return spent

    def fresh_since_request(self, spent: CostSnapshot) -> int:
        """Return the fresh tokens that the session used since a person last asked."""
        return _count_fresh(spent) - self._fresh_at_request

    def carry_over_request(self, spent: CostSnapshot, used: int) -> None:
        """Go on with the count of a person's last request in an agent that carries on a session.

        Args:
            spent: What the session has used so far, as this agent's tracker counts it.
            used: The fresh tokens that the session had used since the request.
        """
        self._fresh_at_request = _count_fresh(spent) - used

    def join_turn(self, spent: CostSnapshot) -> CostSnapshot:
        """Return where the session's turn started, or *spent* outside a session turn.

        A sub-agent runs inside its parent's turn, so what it spends counts toward the
        same per-turn caps instead of getting a full allowance of its own.
        """
        return self._turn_start or spent

    def has_new_spend(self, total_usd: float) -> bool:
        """Return whether some of the session's cost isn't in the daily ledger yet."""
        return total_usd > self.recorded_usd

    def record_new_spend(
        self, read_total_usd: Callable[[], float], write: Callable[[float], None]
    ) -> None:
        """Add what the session has spent since the last call to the daily ledger.

        A turn and a title can finish at the same time, so the lock covers reading the
        total and writing the difference, and each dollar is written once (BB-1368). If
        *write* fails, the next call writes the amount again.

        Args:
            read_total_usd: Returns the session's total cost.
            write: Adds an amount in USD to the ledger.
        """
        with self.saving:
            total_usd = read_total_usd()
            if total_usd > self.recorded_usd:
                write(total_usd - self.recorded_usd)
            self.recorded_usd = total_usd

    def claim_warning(self, message: str) -> bool:
        """Return whether the session has not shown *message* yet, and mark it as shown."""
        with self.saving:
            is_first = message not in self._shown_warnings
            self._shown_warnings.add(message)
            return is_first


def _count_fresh(spent: CostSnapshot) -> int:
    """Return all tokens except those that the provider read from its cache (BB-116)."""
    return spent.total_tokens - spent.cache_read_tokens
