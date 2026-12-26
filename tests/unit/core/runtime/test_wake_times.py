"""The time that a suspended task waits for (BB-685)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from hachi.core.runtime.wake_times import read_wake_time


def test_a_time_keeps_its_moment() -> None:
    in_an_hour = datetime.now(UTC) + timedelta(hours=1)

    assert read_wake_time(f" {in_an_hour.isoformat()} ") == in_an_hour


def test_a_time_without_an_offset_is_local() -> None:
    assert read_wake_time("2999-01-01T09:00:00") == datetime(2999, 1, 1, 9).astimezone()


@pytest.mark.parametrize("text", ["", "tomorrow", "17:00", "email:boss"])
def test_a_text_that_is_no_time_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="is not an ISO-8601 time, such as 2"):
        read_wake_time(text)


def test_a_time_that_is_over_is_refused() -> None:
    """The task would go on at once, wait for the same time again, and so on."""
    with pytest.raises(ValueError, match="'2020-01-01T09:00:00Z' is over. It is 2"):
        read_wake_time("2020-01-01T09:00:00Z")
