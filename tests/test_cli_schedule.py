"""Tests for one-shot schedules created at the command line."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.jobs.scheduler import Scheduler, ScheduleStore


@pytest.mark.parametrize("at", ["2020-01-01T09:00:00", "2020-01-01T09:00:00+02:00"])
def test_add_rejects_past_time_without_saving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at: str
) -> None:
    store = ScheduleStore(tmp_path / "schedules.json")
    monkeypatch.setattr("hachi.cli.commands.schedule._get_scheduler", lambda: Scheduler(store))

    result = CliRunner().invoke(app, ["schedule", "add", "Dentist", "Reminder", "--at", at])

    assert result.exit_code == 2, result.output
    assert "has already passed" in result.output
    assert "UTC" in result.output
    assert "local time" in result.output
    assert store.load() == []


def test_add_keeps_future_time_with_offset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = ScheduleStore(tmp_path / "schedules.json")
    monkeypatch.setattr("hachi.cli.commands.schedule._get_scheduler", lambda: Scheduler(store))
    future = datetime.now(UTC) + timedelta(days=1)
    at = future.astimezone().isoformat()

    result = CliRunner().invoke(app, ["schedule", "add", "Dentist", "Reminder", "--at", at])

    assert result.exit_code == 0, result.output
    (schedule,) = store.load()
    assert schedule.run_at == at
