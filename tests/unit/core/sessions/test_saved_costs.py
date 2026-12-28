"""A saved cost that no call can have had neither stops a chat nor hides its spending (BB-674)."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest

from hachi.core.sessions import SessionStore

TODAY = "2026-12-24"
IMPOSSIBLE = [-0.63, -math.inf, math.inf, 1e300]


@pytest.fixture
def reopen(tmp_path: Path) -> Callable[[float | None], SessionStore]:
    """Return a function that saves this cost everywhere, as an older Hachi did."""
    path = tmp_path / "sessions.db"

    def _reopen(cost: float | None) -> SessionStore:
        store = SessionStore(str(path))
        store.record_daily_cost(TODAY, 1.0)
        store.record_daily_modality_cost(TODAY, "text", 1.0)
        store.links.link(store.start_session("own-model"), "gateway-id")
        store.shutdown()
        with sqlite3.connect(path) as conn:
            conn.execute("UPDATE sessions SET total_cost_usd = ?", (cost,))
            if cost is not None:  # The columns of the ledger don't take NULL.
                conn.execute("UPDATE daily_spend SET total_cost_usd = ?", (cost,))
                conn.execute("UPDATE daily_spend_by_modality SET total_cost_usd = ?", (cost,))
        conn.close()
        return SessionStore(str(path))

    return _reopen


def _cost_of_the_conversation(store: SessionStore) -> float:
    found = store.links.find("gateway-id")
    assert found is not None
    saved = store.links.read(found.saved_id)
    assert saved is not None
    return saved.total_cost_usd


@pytest.mark.parametrize("cost", IMPOSSIBLE)
def test_an_impossible_cost_counts_as_nothing_from_the_next_start(
    reopen: Callable[[float | None], SessionStore], cost: float
) -> None:
    store = reopen(cost)

    store.record_daily_cost(TODAY, 0.25)
    store.record_daily_modality_cost(TODAY, "text", 0.25)

    assert store.get_daily_spend(TODAY) == 0.25
    assert store.get_daily_modality_spend(TODAY) == {"text": 0.25}
    assert _cost_of_the_conversation(store) == 0.0
    store.shutdown()


def test_a_conversation_without_a_saved_cost_starts_at_nothing(
    reopen: Callable[[float | None], SessionStore],
) -> None:
    """NaN is saved as NULL."""
    store = reopen(None)

    assert _cost_of_the_conversation(store) == 0.0
    store.shutdown()


def test_a_possible_cost_stays(reopen: Callable[[float | None], SessionStore]) -> None:
    store = reopen(12.5)

    assert store.get_daily_spend(TODAY) == 12.5
    store.shutdown()
