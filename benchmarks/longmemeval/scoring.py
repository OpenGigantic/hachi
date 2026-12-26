"""Score recall and answers, and say how far a score can move by chance."""

from __future__ import annotations

import random
import statistics
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import TypeVar

T = TypeVar("T")

_RESAMPLES = 10_000
# Standard errors a true gain needs to be found four times out of five at the 5% level.
_POWER_FACTOR = 2.8


@dataclass(frozen=True, slots=True)
class Source:
    """Where a recalled item came from.

    Attributes:
        session: The dataset's session id.
        exchange: The exchange's position in the session, or None for an item made
            from the whole session.
    """

    session: str
    exchange: int | None = None


@dataclass(frozen=True, slots=True)
class Ranks:
    """How well one ranked list found one question's evidence.

    Attributes:
        first: The 1-based rank of the first item from the evidence, or 0.
        complete: The rank by which every piece of evidence had appeared, or 0.
    """

    first: int
    complete: int


@dataclass(frozen=True, slots=True)
class Interval:
    """An estimate and its 95% confidence interval."""

    value: float
    low: float
    high: float


@dataclass(frozen=True, slots=True)
class Change:
    """The difference between two runs of the same questions.

    Attributes:
        difference: The mean difference and its interval.
        smallest: The smallest true difference that this many questions, with this much
            disagreement between the runs, would show four times out of five.
    """

    difference: Interval
    smallest: float


def rank_sessions(items: Sequence[Source | None], evidence: Collection[str]) -> Ranks:
    """Rank the evidence sessions in a ranked list; None is an item of unknown origin."""
    return _rank([item.session if item else None for item in items], evidence)


def rank_exchanges(items: Sequence[Source | None], evidence: Collection[Source]) -> Ranks:
    """Rank the evidence exchanges in a ranked list; whole-session items never match."""
    return _rank(items, evidence)


def _rank(found: Sequence[T | None], wanted: Collection[T]) -> Ranks:
    first = 0
    missing = set(wanted)
    for position, item in enumerate(found, start=1):
        if item is None or item not in wanted:
            continue
        first = first or position
        missing.discard(item)
        if not missing:
            return Ranks(first=first, complete=position)
    return Ranks(first=first, complete=0)


def mean_interval(values: Sequence[float], seed: int = 0) -> Interval:
    """Return the mean over questions, with a bootstrap interval for the choice of questions.

    Args:
        values: One value per question, such as the share of repeats it got right.
        seed: Seeds the resampling, so a report prints the same interval every time.
    """
    if not values:
        return Interval(0.0, 0.0, 0.0)
    rng = random.Random(seed)  # noqa: S311 (resampling, not a secret)
    means = sorted(statistics.fmean(rng.choices(values, k=len(values))) for _ in range(_RESAMPLES))
    low, high = means[int(0.025 * _RESAMPLES)], means[int(0.975 * _RESAMPLES) - 1]
    return Interval(statistics.fmean(values), low, high)


def paired_difference(
    before: Mapping[str, float], after: Mapping[str, float], seed: int = 0
) -> Change:
    """Return how much ``after`` beats ``before`` on the same questions.

    Pairing by question removes the spread between easy and hard questions, so this
    interval is narrower than comparing two averages. A difference is real when the
    interval leaves out 0.

    Args:
        before: Each question's score in the first run.
        after: Each question's score in the second run.
        seed: Seeds the resampling.

    Raises:
        ValueError: When the runs didn't answer the same questions.
    """
    if before.keys() != after.keys():
        raise ValueError("the two runs answered different questions, so they can't be paired")
    differences = [after[question] - before[question] for question in before]
    error = statistics.stdev(differences) / len(differences) ** 0.5 if len(differences) > 1 else 0
    return Change(mean_interval(differences, seed), _POWER_FACTOR * error)


def repeat_spread(runs: Sequence[Mapping[str, bool]]) -> tuple[float, float]:
    """Measure how much repeated runs of one setup disagree.

    Args:
        runs: For each run, whether each question was right.

    Returns:
        The standard deviation of the overall accuracy across runs, and the share of
        questions whose result wasn't the same in every run.
    """
    if len(runs) < 2:
        return 0.0, 0.0
    accuracies = [statistics.fmean(run.values()) for run in runs]
    questions = runs[0].keys()
    flipped = sum(1 for question in questions if len({run[question] for run in runs}) > 1)
    return statistics.stdev(accuracies), flipped / max(1, len(questions))
