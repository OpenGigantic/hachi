"""`hachi schedule` finds a schedule by its name, its id, or the start of its id."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from hachi.jobs.scheduler import Scheduler, ScheduleStore

runner = CliRunner()


def _scheduler() -> Scheduler:
    return Scheduler(ScheduleStore(get_hachi_paths().schedules_file))


@pytest.fixture
def report_id(isolated_hachi_home: Path) -> str:
    """The id of a schedule named "report", next to another one."""
    scheduler = _scheduler()
    scheduler.add(name="backup", task="Back up.", kind="interval", interval_seconds=60)
    schedule = scheduler.add(name="report", task="Report.", kind="cron", cron="0 9 * * 1-5")
    return schedule.schedule_id


@pytest.fixture(params=["name", "start of the id", "id"])
def reference(request: pytest.FixtureRequest, report_id: str) -> str:
    return {"name": "report", "start of the id": report_id[:8], "id": report_id}[request.param]


def test_pause_resume_and_remove_take_what_the_user_can_see(reference: str, report_id: str) -> None:
    """BB-447: `add` asks for a name, but these commands took only the whole id."""
    paused = runner.invoke(app, ["schedule", "pause", reference, "--json"])
    assert json.loads(paused.output) == {"paused": True, "id": report_id}
    assert _scheduler().get(report_id).enabled is False

    resumed = runner.invoke(app, ["schedule", "resume", reference])
    assert (resumed.exit_code, _scheduler().get(report_id).enabled) == (0, True)

    removed = runner.invoke(app, ["schedule", "remove", reference])
    assert removed.exit_code == 0
    assert [s.name for s in _scheduler().list_schedules()] == ["backup"]


def test_show_takes_a_name_and_says_the_time_zone(report_id: str) -> None:
    result = runner.invoke(app, ["schedule", "show", "report"])

    assert report_id in result.output
    assert "0 9 * * 1-5 (UTC)" in result.output


@pytest.mark.parametrize("command", ["pause", "resume", "remove", "run-now", "show"])
def test_a_name_that_two_schedules_have_changes_nothing(report_id: str, command: str) -> None:
    scheduler = _scheduler()
    twin = scheduler.add(name="report", task="Again.", kind="interval", interval_seconds=60)

    result = runner.invoke(app, ["schedule", command, "report"])

    assert result.exit_code == 1
    assert report_id in result.stderr
    assert twin.schedule_id in result.stderr
    assert all(s.enabled for s in _scheduler().list_schedules())
    assert len(_scheduler().list_schedules()) == 3


def test_an_empty_reference_matches_nothing(isolated_hachi_home: Path) -> None:
    """The start of every id is empty, so an unset shell variable must not remove a schedule."""
    _scheduler().add(name="backup", task="Back up.", kind="interval", interval_seconds=60)

    result = runner.invoke(app, ["schedule", "remove", ""])

    assert result.exit_code == 1
    assert len(_scheduler().list_schedules()) == 1


@pytest.mark.parametrize(
    "when", [("--cron", "0 9 * * *"), ("--at", "2031-01-15T09:00"), ("--at", "2031-01-15T03:30Z")]
)
def test_a_new_schedule_uses_the_clock_of_the_computer(
    isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch, when: tuple[str, str]
) -> None:
    """BB-447: "0 9 * * *" ran at 14:30 for a user in India. A time with an offset keeps it."""
    monkeypatch.setenv("HACHI_TIMEZONE", "Asia/Kolkata")

    result = runner.invoke(app, ["schedule", "add", "report", "Report.", *when])

    [schedule] = _scheduler().list_schedules()
    assert schedule.next_run is not None
    next_run = datetime.fromisoformat(schedule.next_run).astimezone(ZoneInfo("Asia/Kolkata"))
    assert f"{next_run:%H:%M}" == "09:00"
    assert f"{next_run:%Y-%m-%d} 09:00 in your time zone" in " ".join(result.output.split())
    assert "03:30 UTC" in result.output


def test_a_cron_schedule_follows_the_change_to_summer_time(
    isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HACHI_TIMEZONE", "Europe/Berlin")
    runner.invoke(app, ["schedule", "add", "report", "Report.", "--cron", "0 9 * * *"])
    [schedule] = _scheduler().list_schedules()

    winter = schedule.compute_next(after=datetime(2031, 1, 15, tzinfo=UTC))
    summer = schedule.compute_next(after=datetime(2031, 7, 15, tzinfo=UTC))

    assert winter is not None and summer is not None
    assert (winter.astimezone(UTC).hour, summer.astimezone(UTC).hour) == (8, 7)


def test_the_help_says_whose_clock_counts() -> None:
    help_text = runner.invoke(app, ["schedule", "add", "--help"]).output

    # CI prints the help in color and with a border.
    words = re.sub(r"\x1b\[[0-9;]*m|│", "", help_text).split()
    assert "on this computer's clock" in " ".join(words)
