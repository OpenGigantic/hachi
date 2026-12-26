"""What a session spends is saved when each call ends, and every dollar once (BB-670)."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Iterator

import pytest

from hachi.core.agent._spend_guard import daily_caps
from hachi.core.llm import (
    CostTracker,
    DailyBudget,
    TokenUsage,
    record_session_spend,
    save_each_call,
    today_utc_str,
)
from hachi.core.sessions import SessionStore

CALL = TokenUsage(input_tokens=1_000, output_tokens=1_000)
PRICE = 0.0125  # CALL on gpt-4o


@pytest.fixture
def store(isolated_hachi_home: object) -> Iterator[SessionStore]:
    opened = SessionStore()
    yield opened
    opened.shutdown()


def _start(store: SessionStore, session_id: str | None = None) -> tuple[CostTracker, str]:
    """Start a session, or carry on one, as an agent does."""
    tracker = CostTracker()
    if session_id is None:
        session_id = store.start_session(model="gpt-4o")
    else:
        saved = store.get_session(session_id) or {}
        tracker.carry_over(saved["total_tokens"], saved["total_cost_usd"])
    save_each_call(tracker, store, session_id)
    return tracker, session_id


def _saved(session_id: str) -> tuple[float, float]:
    """Return what the ledger and the session's row hold, as another process reads them."""
    store = SessionStore()
    try:
        row = store.get_session(session_id) or {}
        return store.get_daily_spend(today_utc_str()), row["total_cost_usd"]
    finally:
        store.shutdown()


def test_a_call_is_saved_when_it_ends_and_not_again_with_its_turn(store: SessionStore) -> None:
    tracker, session_id = _start(store)

    tracker.record("gpt-4o", CALL)
    assert _saved(session_id) == pytest.approx((PRICE, PRICE))

    record_session_spend(tracker, store, session_id)  # the end of the turn
    assert _saved(session_id) == pytest.approx((PRICE, PRICE))


def test_a_session_that_goes_on_after_a_crash_counts_each_call_once(store: SessionStore) -> None:
    crashed, session_id = _start(store)
    crashed.record("gpt-4o", CALL)
    crashed.record("gpt-4o", CALL)

    resumed, _ = _start(store, session_id)
    resumed.record("gpt-4o", CALL)

    assert _saved(session_id) == pytest.approx((3 * PRICE, 3 * PRICE))


def test_calls_that_end_together_are_all_saved(store: SessionStore) -> None:
    tracker, session_id = _start(store)
    others = [_start(store)[0] for _ in range(2)]
    threads = [
        threading.Thread(target=lambda who=who: [who.record("gpt-4o", CALL) for _ in range(20)])
        for who in (tracker, tracker, tracker, *others)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert _saved(session_id) == pytest.approx((100 * PRICE, 60 * PRICE))


def test_a_call_after_the_session_has_ended_is_saved(store: SessionStore) -> None:
    """A sub-agent can end after its session, which has closed its database by then."""
    session_store = SessionStore()
    tracker, session_id = _start(session_store)
    session_store.shutdown()

    tracker.record("gpt-4o", CALL)

    assert _saved(session_id) == pytest.approx((PRICE, PRICE))


def test_a_cost_that_could_not_be_saved_still_counts_and_is_saved_with_the_next_call(
    store: SessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker, session_id = _start(store)
    budget = _budget(store, tracker)
    write = store.record_daily_cost

    def _locked(_date: str, _usd: float) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "record_daily_cost", _locked)
    tracker.record("gpt-4o", CALL)
    assert daily_caps(tracker, budget)[0].spent == pytest.approx(PRICE)

    monkeypatch.setattr(store, "record_daily_cost", write)
    tracker.record("gpt-4o", CALL)
    assert daily_caps(tracker, budget)[0].spent == pytest.approx(2 * PRICE)
    assert _saved(session_id) == pytest.approx((2 * PRICE, 2 * PRICE))


def test_a_sub_agent_that_checks_the_cap_while_a_call_is_saved_counts_it_once(
    store: SessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker, _ = _start(store)
    budget = _budget(store, tracker)
    write, spent = store.record_daily_cost, []

    def _check_during_the_write(date: str, usd: float) -> None:
        write(date, usd)
        checker.start()
        checker.join(timeout=0.2)  # long enough to finish, if nothing held it back

    checker = threading.Thread(target=lambda: spent.append(daily_caps(tracker, budget)[0].spent))
    monkeypatch.setattr(store, "record_daily_cost", _check_during_the_write)
    tracker.record("gpt-4o", CALL)
    checker.join()

    assert spent == [pytest.approx(PRICE)]


def _budget(store: SessionStore, tracker: CostTracker) -> DailyBudget:
    read_ledger: Callable[[], float] = lambda: store.get_daily_spend(today_utc_str())  # noqa: E731
    return DailyBudget(1.0, read_ledger, lambda: tracker.spend_scope.recorded_usd)
