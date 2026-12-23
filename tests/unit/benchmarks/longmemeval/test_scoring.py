"""Tests for the LongMemEval benchmark's scores."""

from __future__ import annotations

import pytest

from benchmarks.longmemeval.scoring import (
    Ranks,
    Source,
    mean_interval,
    paired_difference,
    rank_exchanges,
    rank_sessions,
    repeat_spread,
)


def test_a_session_ranks_by_its_first_item_and_completes_with_the_last_session() -> None:
    items = [None, Source("filler", 0), Source("a", 1), Source("a", 2), Source("b", None)]

    assert rank_sessions(items, {"a", "b"}) == Ranks(first=3, complete=5)
    assert rank_sessions(items, {"a", "missing"}) == Ranks(first=3, complete=0)
    assert rank_sessions(items, {"missing"}) == Ranks(first=0, complete=0)


def test_an_exchange_must_match_exactly() -> None:
    items = [Source("a", None), Source("a", 1), Source("a", 2)]

    assert rank_exchanges(items, {Source("a", 2)}) == Ranks(first=3, complete=3)


def test_an_interval_holds_the_mean_and_repeats_exactly() -> None:
    values = [1.0] * 30 + [0.0] * 10

    interval = mean_interval(values)

    assert interval.value == 0.75
    assert 0.55 < interval.low < 0.75 < interval.high < 0.95
    assert mean_interval(values) == interval


def test_pairing_finds_a_small_steady_gain() -> None:
    before = {f"q{n}": float(n % 2) for n in range(40)}
    after = before | {f"q{n}": 1.0 for n in range(0, 16, 2)}

    change = paired_difference(before, after)

    assert change.difference.value == pytest.approx(0.2)
    assert change.difference.low > 0
    # 2.8 standard errors, for 8 of 40 questions that went from 0 to 1.
    assert change.smallest == pytest.approx(2.8 * 0.4051 / 40**0.5, abs=1e-3)
    assert paired_difference(before, before).difference.high == 0


def test_runs_over_different_questions_cannot_be_paired() -> None:
    with pytest.raises(ValueError, match="different questions"):
        paired_difference({"a": 1.0}, {"b": 1.0})


def test_repeat_spread_counts_the_questions_that_changed() -> None:
    runs = [{"a": True, "b": True}, {"a": True, "b": False}, {"a": True, "b": True}]

    spread, flipped = repeat_spread(runs)

    assert spread == pytest.approx(0.2887, abs=1e-3)
    assert flipped == 0.5
    assert repeat_spread(runs[:1]) == (0.0, 0.0)
