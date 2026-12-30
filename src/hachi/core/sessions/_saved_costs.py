"""Repairs saved costs that no model call can have had."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3

logger = logging.getLogger(__name__)

# At the highest price that Hachi accepts, 1e12 dollars pay for 10 ** 12 tokens.
_FIND = """
    SELECT EXISTS (SELECT 1 FROM sessions WHERE total_cost_usd NOT BETWEEN 0 AND 1e12)
        OR EXISTS (SELECT 1 FROM daily_spend WHERE total_cost_usd NOT BETWEEN 0 AND 1e12)
        OR EXISTS (SELECT 1 FROM daily_spend_by_modality
                   WHERE total_cost_usd NOT BETWEEN 0 AND 1e12)
"""
_REPAIRS = (
    "UPDATE sessions SET total_cost_usd = 0 WHERE total_cost_usd NOT BETWEEN 0 AND 1e12",
    "UPDATE daily_spend SET total_cost_usd = 0 WHERE total_cost_usd NOT BETWEEN 0 AND 1e12",
    "UPDATE daily_spend_by_modality SET total_cost_usd = 0"
    " WHERE total_cost_usd NOT BETWEEN 0 AND 1e12",
)


def repair_saved_costs(conn: sqlite3.Connection) -> None:
    """Set each saved cost that is negative, infinite, or beyond any price to 0.

    An older Hachi saved them for a model with such a price. A negative total hides what is
    spent after it from the caps, and an infinite one refuses every call from then on (BB-674).

    Args:
        conn: The session database, with every table and column in place.
    """
    # Read first, because an update waits for other writers even if it changes nothing.
    [found] = conn.execute(_FIND).fetchone()
    if not found:
        return
    repaired = sum(conn.execute(repair).rowcount for repair in _REPAIRS)
    conn.commit()
    logger.warning("Set %d saved cost(s) that no call can have had to $0", repaired)
