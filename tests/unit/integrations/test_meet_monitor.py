"""The Meet monitor gives up on a meeting that never reports an end time."""

from __future__ import annotations

from typing import Any

import pytest

from hachi.integrations.google import meet


class _Response:
    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._body


class _EndlessMeeting:
    """Answers that the meeting started and is still running, up to a request budget."""

    def __init__(self, budget: int) -> None:
        self.budget = budget
        self.requests = 0

    def __call__(self, url: str, **kwargs: object) -> _Response:
        self.requests += 1
        if self.requests > self.budget:
            raise RuntimeError("request budget spent: the monitor never gave up")
        if url.endswith("/conferenceRecords"):
            return _Response({"conferenceRecords": [{"name": "conferenceRecords/r1"}]})
        return _Response({"name": "conferenceRecords/r1", "startTime": "t"})


def test_a_meeting_that_never_ends_stops_the_monitor_after_eight_hours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-195: the monitor polled a meeting with no end time for as long as Hachi ran."""
    clock = [0.0]
    meeting = _EndlessMeeting(budget=2000)
    monkeypatch.setattr(meet.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        meet.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(meet.httpx, "get", meeting)

    with pytest.raises(RuntimeError) as info:
        meet._poll_for_transcript("abc-defg-hij", {"Authorization": "Bearer t"})

    assert str(info.value) == (
        "Timeout: meeting conferenceRecords/r1 did not end within 8 hours. "
        "Monitor has been stopped."
    )
    assert 8 * 60 * 60 <= clock[0] <= 8 * 60 * 60 + 60
