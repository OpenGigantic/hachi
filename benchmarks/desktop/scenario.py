"""The stages of a day with the app, each measured at rest."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from benchmarks.desktop import window
from benchmarks.desktop.processes import Role
from benchmarks.desktop.sampling import RoleCost, Snapshot, read_load, summarize_roles
from benchmarks.desktop.session import Session, open_app, open_chrome

logger = logging.getLogger(__name__)

PAGES = (
    "/work",
    "/approvals",
    "/memory",
    "/skills",
    "/og",
    "/authoring",
    "/integrations",
    "/review",
    "/settings",
    "/",
)


class Stage(StrEnum):
    """A point in the life of the app at which it is measured."""

    EMPTY_BROWSER = "empty browser"
    IDLE = "idle"
    PAGES = "every page visited"
    TURNS_30 = "30 turns"
    TURNS_100 = "100 turns"
    TURNS_300 = "300 turns"
    IDLE_AFTER = "idle after the turns"
    CLOSED = "window closed"
    REOPENED = "window opened again"
    HIDDEN = "window hidden"


# WebKit ends its drawing process about a minute after the last window has closed.
_CLOSED_SETTLE_S = 90.0
# How many turns the conversation has at each stage.
_TURNS = ((Stage.TURNS_30, 30), (Stage.TURNS_100, 100), (Stage.TURNS_300, 300))


@dataclass(frozen=True, slots=True)
class Measurement:
    """What each role cost at one stage of one trial.

    `discarded` counts the measurements thrown away because other windows covered the page.
    """

    stage: Stage
    roles: Mapping[Role, RoleCost]
    elements: int
    discarded: int
    load: float


@dataclass(frozen=True, slots=True)
class Trial:
    """One run through the stages, with the seconds until the web UI could be used."""

    start_seconds: float | None
    reopen_seconds: float | None
    measurements: tuple[Measurement, ...]


def run_app_trial(binary: Path, most_turns: int) -> Trial:
    """Take the desktop app through every stage.

    Args:
        binary: The program inside the app's bundle.
        most_turns: Leave out the stages with a longer conversation than this.
    """
    with open_app(binary) as (session, start_seconds):
        measurements = _use_web_ui(session, most_turns)
        measurements.append(_measure_visible(session, Stage.IDLE_AFTER))
        window.close_window(session.app.pid)
        measurements.append(_measure(Stage.CLOSED, session.watch_at_rest(_CLOSED_SETTLE_S)))
        reopen_seconds = session.start_again()
        measurements.append(_measure_visible(session, Stage.REOPENED))
        window.hide_app(session.app.pid)
        measurements.append(_measure(Stage.HIDDEN, session.watch_at_rest()))
    return Trial(start_seconds, reopen_seconds, tuple(measurements))


def run_chrome_trial(most_turns: int) -> Trial:
    """Take the same web UI in a Chrome tab through the stages that a browser has too."""
    with open_chrome() as (session, empty):
        measurements = [_measure(Stage.EMPTY_BROWSER, empty), *_use_web_ui(session, most_turns)]
    return Trial(None, None, tuple(measurements))


def _use_web_ui(session: Session, most_turns: int) -> list[Measurement]:
    measurements = [_measure_visible(session, Stage.IDLE)]
    session.page.visit(PAGES)
    measurements.append(_measure_visible(session, Stage.PAGES))
    done = 0
    for stage, turns in _TURNS:
        if turns <= most_turns:
            session.page.chat(turns - done)
            done = turns
            measurements.append(_measure_visible(session, stage))
    return measurements


def _measure_visible(session: Session, stage: Stage) -> Measurement:
    reading = session.read_visible()
    return _measure(stage, reading.snapshots, reading.elements, reading.discarded)


def _measure(
    stage: Stage, snapshots: list[Snapshot], elements: int = 0, discarded: int = 0
) -> Measurement:
    logger.info("Measured: %s", stage)
    return Measurement(stage, summarize_roles(snapshots), elements, discarded, read_load())
