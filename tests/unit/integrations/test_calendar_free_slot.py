"""google_find_free_time returns the first free working-hours slot of the requested length."""

from __future__ import annotations

import datetime
import zoneinfo
from typing import Any

import pytest

from hachi.integrations.google.calendar import CalendarService

NEW_YORK = "America/New_York"
_TZ = zoneinfo.ZoneInfo(NEW_YORK)


class _FreeBusyClient:
    """Answers the freeBusy query with a fixed busy list and records the request."""

    def __init__(self, busy: list[dict[str, str]]) -> None:
        self.busy = busy
        self.requests: list[dict[str, Any]] = []

    def post(self, endpoint: str, json_data: dict[str, Any] | None = None, **_: Any) -> Any:
        self.requests.append(json_data or {})
        return {"calendars": {"primary": {"busy": self.busy}}}


def _find(
    monkeypatch: pytest.MonkeyPatch,
    now: str,
    busy: list[dict[str, str]],
    *,
    duration_minutes: int = 60,
    days_ahead: int = 3,
) -> str:
    fixed = datetime.datetime.fromisoformat(now).replace(tzinfo=_TZ)
    monkeypatch.setattr(
        "hachi.integrations.google.calendar._actions._now", lambda tz: fixed.astimezone(tz)
    )
    service = CalendarService(client=_FreeBusyClient(busy))  # type: ignore[arg-type]
    return service.find_free_time(
        duration_minutes=duration_minutes, days_ahead=days_ahead, timezone=NEW_YORK
    )


def _busy(start: str, end: str) -> dict[str, str]:
    """A busy window in New York wall time, sent the way Google sends it (UTC, with Z)."""

    def as_utc(wall: str) -> str:
        local = datetime.datetime.fromisoformat(wall).replace(tzinfo=_TZ)
        return local.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    return {"start": as_utc(start), "end": as_utc(end)}


def test_a_free_day_offers_the_next_hour_from_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-196: the tool ignored duration_minutes and never named a slot."""
    result = _find(monkeypatch, "2026-06-15T10:15:00", [])

    assert (
        "First free 60-minute slot in working hours (09:00 to 17:00): "
        "2026-06-15 10:15 to 11:15 (America/New_York)." in result
    )


def test_a_gap_too_short_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    busy = [
        _busy("2026-06-15T10:00:00", "2026-06-15T12:00:00"),
        _busy("2026-06-15T12:30:00", "2026-06-15T16:00:00"),
    ]

    result = _find(monkeypatch, "2026-06-15T10:15:00", busy)

    assert "2026-06-15 16:00 to 17:00 (America/New_York)." in result
    assert "Busy slots found" in result


def test_the_duration_decides_which_gap_fits(monkeypatch: pytest.MonkeyPatch) -> None:
    busy = [
        _busy("2026-06-15T10:00:00", "2026-06-15T12:00:00"),
        _busy("2026-06-15T12:30:00", "2026-06-15T16:00:00"),
    ]

    result = _find(monkeypatch, "2026-06-15T10:15:00", busy, duration_minutes=30)

    assert "First free 30-minute slot" in result
    assert "2026-06-15 12:00 to 12:30 (America/New_York)." in result


def test_a_full_day_moves_to_the_next_morning(monkeypatch: pytest.MonkeyPatch) -> None:
    busy = [_busy("2026-06-15T09:00:00", "2026-06-15T17:00:00")]

    result = _find(monkeypatch, "2026-06-15T08:00:00", busy)

    assert "2026-06-16 09:00 to 10:00 (America/New_York)." in result


def test_after_hours_the_search_starts_the_next_morning(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _find(monkeypatch, "2026-06-15T18:30:00", [])

    assert "2026-06-16 09:00 to 10:00 (America/New_York)." in result


def test_no_slot_in_range_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    busy = [_busy("2026-06-15T09:00:00", "2026-06-17T17:00:00")]

    result = _find(monkeypatch, "2026-06-15T09:00:00", busy, days_ahead=2)

    assert "No free 60-minute slot in working hours (09:00 to 17:00) in the next 2 days." in result


def test_a_slot_longer_than_the_working_day_is_never_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _find(monkeypatch, "2026-06-15T09:00:00", [], duration_minutes=9 * 60, days_ahead=1)

    assert "No free 540-minute slot" in result


def test_a_duration_below_one_minute_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _find(monkeypatch, "2026-06-15T10:00:00", [], duration_minutes=0)

    assert result == "❌ duration_minutes must be at least 1."


def test_a_busy_window_that_cannot_be_read_keeps_the_busy_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    busy = [{"start": "soon", "end": "later"}]

    result = _find(monkeypatch, "2026-06-15T10:00:00", busy)

    assert result.startswith("Busy slots found (America/New_York): ")
    assert "First free" not in result
