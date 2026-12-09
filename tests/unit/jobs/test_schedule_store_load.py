"""ScheduleStore.load reads a corrupt schedules file as no schedules instead of failing."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

import pytest

from hachi.jobs.scheduler import Schedule, ScheduleStore

if TYPE_CHECKING:
    from pathlib import Path

VALID = {
    "schedule_id": "s1",
    "name": "poll",
    "task": "check",
    "kind": "interval",
    "interval_seconds": 60,
    "created_at": "2026-01-01T00:00:00+00:00",
}

CORRUPT = {
    "empty file": b"",
    "not json": b"not json",
    "truncated": json.dumps([VALID]).encode()[:-3],
    "invalid utf-8": b"\xff\xfe\x00[",
    "too deeply nested": b"[" * 100_000 + b"]" * 100_000,
    "not a list": b"null",
    "a list of numbers": b"[1]",
    "a record without a kind": b'[{"name": "poll"}]',
    "an unknown kind": json.dumps([{**VALID, "kind": "hourly"}]).encode(),
    "an unknown field": json.dumps([{**VALID, "priority": "high"}]).encode(),
}


@pytest.mark.parametrize("content", CORRUPT.values(), ids=list(CORRUPT))
def test_a_corrupt_file_loads_as_no_schedules(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: bytes
) -> None:
    path = tmp_path / "schedules.json"
    path.write_bytes(content)

    with caplog.at_level(logging.WARNING, logger="hachi.jobs.scheduler"):
        assert ScheduleStore(path).load() == []
    assert any("Failed to load schedules" in r.getMessage() for r in caplog.records)


def test_a_valid_file_loads(tmp_path: Path) -> None:
    path = tmp_path / "schedules.json"
    path.write_text(json.dumps([VALID]), encoding="utf-8")

    [schedule] = ScheduleStore(path).load()
    assert schedule.schedule_id == "s1"
    assert schedule.timezone == "utc"


def test_save_then_load_round_trips(tmp_path: Path) -> None:
    store = ScheduleStore(tmp_path / "nested" / "schedules.json")
    schedules = [Schedule.from_dict(VALID)]

    store.save(schedules)

    assert store.load() == schedules
    assert [p.name for p in store._path.parent.glob(".schedules-*")] == []
