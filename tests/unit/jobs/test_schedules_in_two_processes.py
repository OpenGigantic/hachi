"""Two processes, such as the gateway and `hachi schedule`, share one schedules file.

Each ``Scheduler`` here has its own store, as it has in a process of its own.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hachi.jobs.scheduler import Schedule, ScheduleKind, Scheduler, ScheduleStore

_START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
_LATER = _START + timedelta(minutes=1)

# Runs what is due, and dies in the middle of it, as a process does that is killed.
_DIES_DURING_A_RUN = """
import os, sys
from datetime import datetime
from pathlib import Path
from hachi.jobs.scheduler import Scheduler, ScheduleStore

def fire(schedule):
    print("sent", flush=True)
    os._exit(9)

Scheduler(ScheduleStore(Path(sys.argv[1]))).tick(fire, datetime.fromisoformat(sys.argv[2]))
"""


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "schedules.json"


def _open(path: Path) -> Scheduler:
    return Scheduler(ScheduleStore(path))


def _add(scheduler: Scheduler, name: str = "report", **timing: object) -> Schedule:
    """Add a schedule that is due at ``_START`` if no other timing is given."""
    timing = timing or {"kind": ScheduleKind.ONCE, "run_at": _START.isoformat()}
    return scheduler.add(name=name, task="Write it.", now=_START, **timing)  # type: ignore[arg-type]


def _names(scheduler: Scheduler) -> list[str]:
    return [schedule.name for schedule in scheduler.list_schedules()]


def _die_during_a_run(path: Path, now: datetime) -> None:
    command = [sys.executable, "-c", _DIES_DURING_A_RUN, str(path), now.isoformat()]
    died = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    assert (died.returncode, died.stdout) == (9, "sent\n"), died.stderr


def test_a_schedule_that_another_process_adds_fires_and_stays(path: Path) -> None:
    """BB-408: the gateway never saw it, and erased it with its next write."""
    gateway = _open(path)
    old = _add(gateway, "old")
    _add(_open(path), "new")

    fired: list[str] = []
    gateway.tick(lambda schedule: fired.append(schedule.name), _LATER)
    gateway.set_enabled(old.schedule_id, enabled=False)

    assert fired == ["old", "new"]
    assert _names(_open(path)) == ["old", "new"]


def test_a_schedule_that_another_process_removes_stops_and_stays_away(path: Path) -> None:
    """BB-408: `hachi schedule remove` said "Removed", and the job kept firing."""
    gateway = _open(path)
    _add(gateway, "kept")
    gone = _add(gateway, "gone")
    assert _open(path).cancel(gone.schedule_id)

    fired: list[str] = []
    gateway.tick(lambda schedule: fired.append(schedule.name), _LATER)

    assert fired == ["kept"]
    assert _names(gateway) == _names(_open(path)) == ["kept"]


def test_a_schedule_that_another_process_pauses_does_not_fire(path: Path) -> None:
    gateway = _open(path)
    schedule = _add(gateway)
    assert _open(path).set_enabled(schedule.schedule_id, enabled=False)

    assert gateway.tick(lambda _schedule: None, _LATER) == []
    assert not _open(path).list_schedules()[0].enabled


def test_a_schedule_removed_during_its_run_does_not_come_back(path: Path) -> None:
    gateway = _open(path)
    schedule = _add(gateway, kind=ScheduleKind.INTERVAL, interval_seconds=30)

    def _remove_it(_schedule: Schedule) -> None:
        assert _open(path).cancel(schedule.schedule_id)

    assert len(gateway.tick(_remove_it, _LATER)) == 1
    assert _names(_open(path)) == []


def test_schedules_added_at_the_same_time_are_all_kept(path: Path) -> None:
    openers = [_open(path) for _ in range(8)]
    threads = [
        threading.Thread(target=_add, args=(scheduler, f"job-{number}"))
        for number, scheduler in enumerate(openers)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(_names(_open(path))) == [f"job-{number}" for number in range(8)]


def test_a_run_in_progress_is_not_started_by_another_process(path: Path) -> None:
    """BB-409: `hachi schedule run-due` next to the gateway ran a job twice."""
    gateway = _open(path)
    schedule = _add(gateway)
    cron = _open(path)
    runs: list[str] = []

    def _fire_while_cron_looks(_schedule: Schedule) -> None:
        runs.append("gateway")
        cron.tick(lambda _s: runs.append("cron"), _LATER)
        cron.run_now(schedule.schedule_id, lambda _s: runs.append("run-now"), _LATER)

    gateway.tick(_fire_while_cron_looks, _LATER)
    cron.tick(lambda _s: runs.append("cron, later"), _LATER)

    assert runs == ["gateway"]


def test_a_run_that_a_crash_ended_is_not_repeated(path: Path) -> None:
    """BB-409: the job was marked as run only afterwards, so a restart sent it all again."""
    _add(_open(path))
    _die_during_a_run(path, _LATER)

    restarted = _open(path)

    assert restarted.tick(lambda _schedule: None, _LATER + timedelta(minutes=5)) == []
    [schedule] = restarted.list_schedules()
    assert (schedule.enabled, schedule.next_run, schedule.run_count) == (False, None, 1)


def test_a_recurring_job_goes_on_after_a_crash(path: Path) -> None:
    _add(_open(path), kind=ScheduleKind.INTERVAL, interval_seconds=3600)
    due = _START + timedelta(hours=1)
    _die_during_a_run(path, due)

    restarted = _open(path)

    assert restarted.tick(lambda _schedule: None, due + timedelta(minutes=30)) == []
    assert len(restarted.tick(lambda _schedule: None, due + timedelta(hours=1))) == 1


def test_missed_runs_after_a_crash_give_one_catch_up_run(path: Path) -> None:
    _add(_open(path), kind=ScheduleKind.INTERVAL, interval_seconds=3600)
    due = _START + timedelta(hours=1)
    _die_during_a_run(path, due)

    restarted = _open(path)
    much_later = due + timedelta(days=2)

    assert len(restarted.tick(lambda _schedule: None, much_later)) == 1
    assert restarted.tick(lambda _schedule: None, much_later) == []


def test_a_damaged_file_is_kept_aside_when_a_schedule_is_added(path: Path) -> None:
    """The next write replaced the damaged file, and every schedule in it was gone."""
    path.write_text('[{"schedule_id": "a", "name": "important"', encoding="utf-8")

    _add(_open(path), "new")

    assert _names(_open(path)) == ["new"]
    [copy] = path.parent.glob("schedules.json.corrupt-*")
    assert "important" in copy.read_text(encoding="utf-8")
