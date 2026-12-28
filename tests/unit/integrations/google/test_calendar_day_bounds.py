"""BB-1465: a calendar day starts at midnight in the user's timezone, not in UTC."""

from __future__ import annotations

import datetime
from unittest.mock import MagicMock

import pytest

from hachi.integrations.google.calendar import CalendarService
from hachi.integrations.google.planning import PlanningService

IST = datetime.timedelta(hours=5, minutes=30)


@pytest.mark.parametrize("which", ["calendar", "planning"])
def test_a_day_covers_local_midnight_to_midnight(
    monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    monkeypatch.setenv("HACHI_TIMEZONE", "Asia/Kolkata")
    client = MagicMock()
    client.get.return_value = {"items": []}
    if which == "calendar":
        CalendarService(client=client).get_events_for_date("2026-03-02")
    else:
        PlanningService(client=client)._fetch_events("2026-03-02")
    params = client.get.call_args.kwargs["params"]
    start = datetime.datetime.fromisoformat(params["timeMin"])
    end = datetime.datetime.fromisoformat(params["timeMax"])
    assert start == datetime.datetime(2026, 3, 2, tzinfo=datetime.timezone(IST))
    assert end == datetime.datetime(2026, 3, 3, tzinfo=datetime.timezone(IST))
