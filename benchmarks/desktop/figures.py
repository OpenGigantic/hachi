"""The statistics of the benchmark: spreads over trials, and growth over time."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations
from statistics import median


@dataclass(frozen=True, slots=True)
class Spread:
    """The middle value of several trials, and how far they lie apart."""

    median: float
    min: float
    max: float
    trials: int


def spread(values: Sequence[float]) -> Spread:
    """Summarize one figure over all trials."""
    return Spread(median(values), min(values), max(values), len(values))


def growth_per_unit(points: Sequence[tuple[float, float]]) -> float:
    """Return the slope of a line through `points`, as the median slope between any two.

    A few readings far from the rest, such as one taken while WebKit draws, hardly move this
    slope (the Theil-Sen estimator), while they tilt a least squares fit.

    Raises:
        ValueError: If no two points have different positions.
    """
    slopes = [(b[1] - a[1]) / (b[0] - a[0]) for a, b in combinations(points, 2) if a[0] != b[0]]
    if not slopes:
        raise ValueError("A slope needs two points at different positions.")
    return median(slopes)
