"""The zone that Hachi uses has the same summer time as the clock of the computer (BB-790)."""

from __future__ import annotations

import datetime as real_datetime
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from hachi.core.config import _timezones, resolve_timezone_name, resolve_tzinfo

pytestmark = pytest.mark.skipif(not hasattr(time, "tzset"), reason="Windows can't change its zone")

SetClock = Callable[[str], None]


@pytest.fixture
def set_clock(monkeypatch: pytest.MonkeyPatch, isolated_hachi_home: Path) -> Iterator[SetClock]:
    """Set the zone of this process with ``TZ``, on a computer whose zone files say nothing."""
    monkeypatch.delenv("HACHI_TIMEZONE", raising=False)
    monkeypatch.setattr(_timezones, "LOCALTIME_SYMLINK", isolated_hachi_home / "none")
    monkeypatch.setattr(_timezones, "ETC_TIMEZONE_FILE", isolated_hachi_home / "none")
    with monkeypatch.context() as patch:

        def _set(value: str) -> None:
            patch.setenv("TZ", value)
            time.tzset()

        yield _set
    time.tzset()


def _follows_the_clock() -> bool:
    """Return whether Hachi's zone and this computer have the same time in each week of a year."""
    zone = resolve_tzinfo()
    weeks = [datetime.now().astimezone() + timedelta(weeks=week) for week in range(52)]
    return all(
        moment.astimezone(zone).utcoffset()
        == datetime.fromtimestamp(moment.timestamp()).astimezone().utcoffset()
        for moment in weeks
    )


@pytest.mark.parametrize(
    "rule",
    [
        "CET-1CEST,M3.5.0,M10.5.0/3",
        "EST5EDT,M3.2.0,M11.1.0",
        "GMT0BST,M3.5.0/1,M10.5.0",
        "AEST-10AEDT,M10.1.0,M4.1.0/3",
        "JST-9",
        "XXX-1YYY,M3.5.0,M10.5.0/3",  # As on Windows, whose names for zones are other ones.
    ],
)
def test_a_rule_keeps_its_summer_time(set_clock: SetClock, rule: str) -> None:
    set_clock(rule)

    assert _follows_the_clock()


@pytest.mark.parametrize("rule", ["CET-1CEST", "GMT0BST", "EST5EDT"])
def test_a_rule_without_dates_gets_a_zone_with_summer_time(
    set_clock: SetClock, monkeypatch: pytest.MonkeyPatch, rule: str
) -> None:
    """BB-814: the C library then uses the dates of the USA, which no zone in Europe has."""

    class _InWinter(datetime):
        @classmethod
        def now(cls, tz: real_datetime.tzinfo | None = None) -> _InWinter:
            return cls(2026, 1, 15, 12, tzinfo=tz)

    clock = SimpleNamespace(datetime=_InWinter, timedelta=timedelta, UTC=real_datetime.UTC)
    monkeypatch.setattr(_timezones, "datetime", clock)
    set_clock(rule)

    zone = resolve_tzinfo()

    winter, summer = datetime(2026, 1, 15, 12), datetime(2026, 7, 15, 12)
    for moment in (winter, summer):
        assert moment.replace(tzinfo=zone).utcoffset() == moment.astimezone().utcoffset()


@pytest.mark.parametrize("prefix", ["", ":"])
@pytest.mark.parametrize("zone", ["Europe/Berlin", "America/New_York", "Europe/London"])
def test_a_link_to_a_zone_file_names_the_zone(
    set_clock: SetClock, tmp_path: Path, zone: str, prefix: str
) -> None:
    """``TZ=:/etc/localtime`` is a common setting of Linux servers."""
    link = tmp_path / "localtime"
    link.symlink_to(f"/usr/share/zoneinfo/{zone}")

    set_clock(f"{prefix}{link}")

    assert resolve_timezone_name() == zone


def test_a_copy_of_a_zone_file_leaves_the_name_to_the_other_sources(
    set_clock: SetClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy, name = tmp_path / "localtime", tmp_path / "timezone"
    copy.write_bytes(Path("/usr/share/zoneinfo/Europe/Berlin").read_bytes())
    name.write_text("Europe/Berlin\n", encoding="utf-8")
    monkeypatch.setattr(_timezones, "LOCALTIME_SYMLINK", copy)
    monkeypatch.setattr(_timezones, "ETC_TIMEZONE_FILE", name)

    set_clock(f":{copy}")

    assert resolve_timezone_name() == "Europe/Berlin"
