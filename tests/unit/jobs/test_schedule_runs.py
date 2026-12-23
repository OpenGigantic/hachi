"""What a scheduler remembers about each run of a schedule."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hachi.jobs.scheduler import (
    RunNotStartedError,
    RunOutcome,
    RunResult,
    Schedule,
    ScheduleKind,
    Scheduler,
    ScheduleStore,
)

_START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
_DUE = _START + timedelta(minutes=1)
_DIES = """
import os, sys
from datetime import datetime
from pathlib import Path
from hachi.jobs.scheduler import Scheduler, ScheduleStore

scheduler = Scheduler(ScheduleStore(Path(sys.argv[1])))
scheduler.tick(lambda schedule: os._exit(9), datetime.fromisoformat(sys.argv[2]))
"""


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "schedules.json"


@pytest.fixture
def scheduler(path: Path) -> Scheduler:
    return Scheduler(ScheduleStore(path))


@pytest.fixture
def schedule(scheduler: Scheduler) -> Schedule:
    return scheduler.add(
        name="poll", task="Look.", kind=ScheduleKind.INTERVAL, interval_seconds=60, now=_START
    )


def _outcomes(scheduler: Scheduler, schedule: Schedule) -> list[RunOutcome]:
    return [run.outcome for run in scheduler.runs(schedule.schedule_id)]


def test_a_run_is_recorded_with_its_outcome(scheduler: Scheduler, schedule: Schedule) -> None:
    """BB-410: every run counted as completed, however it ended."""
    refused = RunResult(RunOutcome.REFUSED, "It sends data out.", "conversation-1", 0.02)

    scheduler.tick(lambda _s: refused, _DUE)
    scheduler.tick(lambda _s: None, _DUE + timedelta(minutes=1))

    latest, first = scheduler.runs(schedule.schedule_id)
    assert latest.outcome is RunOutcome.COMPLETED
    assert (first.outcome, first.detail) == (RunOutcome.REFUSED, "It sends data out.")
    assert (first.session_id, first.cost_usd) == ("conversation-1", 0.02)
    assert first.started_at == _DUE.isoformat()
    assert first.finished_at is not None
    assert schedule.run_count == 2


def test_a_run_in_progress_shows_as_running_in_every_process(
    path: Path, scheduler: Scheduler, schedule: Schedule
) -> None:
    seen: list[list[RunOutcome]] = []

    def _fire(_schedule: Schedule) -> None:
        other = Scheduler(ScheduleStore(path))
        seen.append(_outcomes(other, schedule))
        assert other.is_running(schedule.schedule_id)
        assert other.due(_DUE) == []

    scheduler.tick(_fire, _DUE)

    assert seen == [[RunOutcome.RUNNING]]
    assert _outcomes(scheduler, schedule) == [RunOutcome.COMPLETED]


def test_a_run_that_a_crash_ended_shows_as_interrupted(
    path: Path, scheduler: Scheduler, schedule: Schedule
) -> None:
    command = [sys.executable, "-c", _DIES, str(path), _DUE.isoformat()]
    assert subprocess.run(command, timeout=60, check=False).returncode == 9

    [run] = scheduler.runs(schedule.schedule_id)

    assert run.outcome is RunOutcome.INTERRUPTED
    assert "isn't repeated" in run.detail
    assert run.finished_at is None
    assert schedule.next_run == (_DUE + timedelta(minutes=1)).isoformat()


def test_a_run_that_raises_is_recorded_and_stays_due(
    scheduler: Scheduler, schedule: Schedule
) -> None:
    def _fail(_schedule: Schedule) -> None:
        raise RuntimeError("no connection, key sk-ant-api03-" + "a" * 40)

    assert scheduler.tick(_fail, _DUE) == []

    [run] = scheduler.runs(schedule.schedule_id)
    assert run.outcome is RunOutcome.FAILED
    assert run.detail.startswith("no connection")
    assert "sk-ant" not in run.detail
    assert schedule in scheduler.due(_DUE)


def test_a_run_that_never_began_leaves_no_trace(scheduler: Scheduler, schedule: Schedule) -> None:
    def _stop(_schedule: Schedule) -> None:
        raise RunNotStartedError("the gateway is stopping")

    assert scheduler.tick(_stop, _DUE) == []

    assert scheduler.runs(schedule.schedule_id) == []
    assert scheduler.due(_DUE) == [schedule]


def test_a_manual_run_that_a_crash_ended_keeps_the_time_of_the_next_one(
    path: Path, scheduler: Scheduler
) -> None:
    """Only the run that was due is used up by a crash."""
    tonight = scheduler.add(
        name="once", task="x", kind="once", run_at=(_START + timedelta(hours=9)).isoformat()
    )
    script = _DIES.replace("scheduler.tick(", f"scheduler.run_now({tonight.schedule_id!r}, ")
    command = [sys.executable, "-c", script, str(path), _START.isoformat()]
    assert subprocess.run(command, timeout=60, check=False).returncode == 9

    assert _outcomes(scheduler, tonight) == [RunOutcome.INTERRUPTED]
    assert scheduler.due(_START + timedelta(hours=9)) == [tonight]


def test_only_the_last_runs_are_kept_and_a_removed_schedule_keeps_none(
    path: Path, scheduler: Scheduler, schedule: Schedule
) -> None:
    for minute in range(25):
        scheduler.tick(lambda _s: None, _DUE + timedelta(minutes=minute))
    runs = scheduler.runs(schedule.schedule_id)
    assert len(runs) == 20
    assert runs[0].started_at == (_DUE + timedelta(minutes=24)).isoformat()

    scheduler.cancel(schedule.schedule_id)

    assert json.loads((path.parent / "schedules-runs.json").read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("content", ["not json", "{}", '[{"outcome": "a new one"}]'])
def test_runs_that_cannot_be_read_do_not_stop_the_schedules(
    path: Path, scheduler: Scheduler, schedule: Schedule, content: str
) -> None:
    (path.parent / "schedules-runs.json").write_text(content, encoding="utf-8")

    assert len(scheduler.tick(lambda _s: None, _DUE)) == 1
    assert _outcomes(scheduler, schedule) == [RunOutcome.COMPLETED]
