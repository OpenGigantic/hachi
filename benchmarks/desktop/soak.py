"""A long run that shows whether the app keeps memory it no longer needs."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from benchmarks.desktop import window
from benchmarks.desktop.figures import growth_per_unit
from benchmarks.desktop.processes import Role
from benchmarks.desktop.sampling import summarize_roles, watch
from benchmarks.desktop.session import Session, open_app

logger = logging.getLogger(__name__)

TURNS_PER_ROUND = 10
_PAGES = ("/work", "/skills", "/settings", "/")
_WINDOW_S = 3.0
_REST_BETWEEN_POINTS_S = 7.0
# The first rounds fill caches, which is growth that ends.
_WARM_UP_SHARE = 1 / 3


@dataclass(frozen=True, slots=True)
class Point:
    """The memory of each role after some turns, and after some hours."""

    turns: int
    hours: float
    mean_mb: Mapping[Role, float]


@dataclass(frozen=True, slots=True)
class Growth:
    """How fast the processes with one role grow, in use and at rest."""

    mb_per_100_turns: float
    mb_per_hour_at_rest: float


@dataclass(frozen=True, slots=True)
class Soak:
    """The points of a long run: first in use, then at rest with the window hidden."""

    in_use: tuple[Point, ...]
    at_rest: tuple[Point, ...]


def run_soak(binary: Path, rounds: int, rest_minutes: float) -> Soak:
    """Use the app for a while, then leave it alone.

    Each round starts a new conversation, so the page never has more to show than ten turns and
    four pages need. Memory that still grows from round to round is kept without a use.

    Args:
        binary: The program inside the app's bundle.
        rounds: How many conversations to have.
        rest_minutes: How long to watch the hidden app afterwards.
    """
    with open_app(binary) as (session, _):
        started_at = time.monotonic()
        in_use = []
        for number in range(1, rounds + 1):
            session.page.start_conversation()
            session.page.chat(TURNS_PER_ROUND)
            session.page.visit(_PAGES)
            in_use.append(_take_point(session, number * TURNS_PER_ROUND, started_at))
            logger.info("Soak: round %d of %d", number, rounds)
        window.hide_app(session.app.pid)
        rest_ends_at = time.monotonic() + 60 * rest_minutes
        at_rest = []
        while time.monotonic() < rest_ends_at:
            time.sleep(_REST_BETWEEN_POINTS_S)
            at_rest.append(_take_point(session, rounds * TURNS_PER_ROUND, started_at))
    return Soak(tuple(in_use), tuple(at_rest))


def measure_growth(soak: Soak, role: Role) -> Growth:
    """Return how fast one role's memory grows once it has warmed up."""
    in_use = _skip_warm_up(soak.in_use)
    at_rest = _skip_warm_up(soak.at_rest)
    return Growth(
        growth_per_unit([(point.turns / 100, point.mean_mb[role]) for point in in_use]),
        growth_per_unit([(point.hours, point.mean_mb[role]) for point in at_rest]),
    )


def _skip_warm_up(points: Sequence[Point]) -> Sequence[Point]:
    return points[int(len(points) * _WARM_UP_SHARE) :]


def _take_point(session: Session, turns: int, started_at: float) -> Point:
    costs = summarize_roles(watch(session.app.pid, session.gateway.pid, _WINDOW_S))
    hours = (time.monotonic() - started_at) / 3600
    return Point(turns, hours, {role: cost.mean_mb for role, cost in costs.items()})
