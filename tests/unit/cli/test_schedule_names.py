"""`hachi schedule` finds a schedule by its name, its id, or the start of its id."""

from __future__ import annotations

import json
from pathlib import Path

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


def test_adding_a_cron_schedule_says_the_time_zone(
    isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-447: "0 9 * * *" ran at 14:30 for a user in India, and nothing said why."""
    monkeypatch.setenv("HACHI_TIMEZONE", "Asia/Kolkata")

    result = runner.invoke(app, ["schedule", "add", "report", "Report.", "--cron", "0 9 * * *"])

    assert "09:00 UTC" in result.output
    assert "14:30" in result.output
    help_text = runner.invoke(app, ["schedule", "add", "--help"]).output
    assert "cron in UTC" in " ".join(help_text.replace("│", "").split())
