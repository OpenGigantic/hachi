"""Scheduler.add returns the existing schedule for a retried create inside the window.

Two requests are the same schedule only when every user-meaningful field matches.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from hachi.jobs.scheduler import Scheduler, ScheduleStore

if TYPE_CHECKING:
    from pathlib import Path

T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
# Both timing fields are set, so a request can differ from it in its kind alone.
BASE: dict[str, Any] = {
    "name": "standup",
    "task": "post the standup",
    "kind": "interval",
    "interval_seconds": 3600,
    "cron": "0 9 * * *",
}
ONE_FIELD_DIFFERS = {
    "name": {"name": "retro"},
    "task": {"task": "post the retro"},
    "kind": {"kind": "cron"},
    "run_at": {"run_at": "2026-03-03T09:00:00+00:00"},
    "interval_seconds": {"interval_seconds": 7200},
    "cron": {"cron": "0 10 * * *"},
    "timezone": {"timezone": "Asia/Kolkata"},
    "deliver_to": {"deliver_to": "log"},
    "webhook_url": {"webhook_url": "https://example.com/hook"},
    "condition_skill": {"condition_skill": "is_workday"},
}


@pytest.fixture
def scheduler(tmp_path: Path) -> Scheduler:
    return Scheduler(ScheduleStore(tmp_path / "schedules.json"))


def test_a_retried_create_returns_the_existing_schedule(scheduler: Scheduler) -> None:
    first = scheduler.add(**BASE, now=T0)
    again = scheduler.add(**BASE, now=T0 + timedelta(seconds=60))

    assert again is first
    assert len(scheduler.list_schedules()) == 1


@pytest.mark.parametrize("change", ONE_FIELD_DIFFERS.values(), ids=list(ONE_FIELD_DIFFERS))
def test_any_differing_field_makes_a_new_schedule(
    scheduler: Scheduler, change: dict[str, Any]
) -> None:
    first = scheduler.add(**BASE, now=T0)
    other = scheduler.add(**{**BASE, **change}, now=T0)

    assert other is not first
    assert len(scheduler.list_schedules()) == 2


def test_a_create_after_the_window_makes_a_new_schedule(scheduler: Scheduler) -> None:
    first = scheduler.add(**BASE, now=T0)
    later = scheduler.add(**BASE, now=T0 + timedelta(seconds=61))

    assert later is not first


def test_a_zero_window_turns_dedup_off(scheduler: Scheduler) -> None:
    first = scheduler.add(**BASE, now=T0, dedup_window_seconds=0)
    again = scheduler.add(**BASE, now=T0, dedup_window_seconds=0)

    assert again is not first
