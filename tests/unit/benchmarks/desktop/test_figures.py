"""Tests for the spread over trials and the growth over time."""

from __future__ import annotations

import pytest

from benchmarks.desktop.figures import Spread, growth_per_unit, spread


def test_spread_gives_the_middle_and_both_ends() -> None:
    assert spread([30.0, 10.0, 12.0]) == Spread(median=12.0, min=10.0, max=30.0, trials=3)


def test_growth_is_the_slope_of_a_line() -> None:
    assert growth_per_unit([(0, 5.0), (1, 7.0), (3, 11.0)]) == pytest.approx(2.0)


def test_memory_that_stays_the_same_does_not_grow() -> None:
    assert growth_per_unit([(0, 60.0), (1, 60.0), (2, 60.0)]) == 0.0


def test_a_few_readings_far_from_the_rest_hardly_move_the_growth() -> None:
    steady = [(float(hour), 100.0 + 2.0 * hour) for hour in range(20)]
    with_peaks = [(hour, mb + 75.0 if hour in (4, 17) else mb) for hour, mb in steady]

    assert growth_per_unit(with_peaks) == pytest.approx(2.0, abs=0.3)


def test_growth_needs_two_positions() -> None:
    with pytest.raises(ValueError, match="two points"):
        growth_per_unit([(1, 5.0), (1, 6.0)])
