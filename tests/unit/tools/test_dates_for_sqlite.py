"""Dates and times that SQLite's own functions can't read, or read in another zone."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SHIFTS = "day,begin,end\n2026-03-02,8:15,17:00\n2026-03-03,9:00,16:30\n2026-03-04,10:00,18:30\n"
_FULL_SHIFTS = _SHIFTS.replace("8:15", "08:15").replace("9:00", "09:00")
_COMPACT = "day,n\n20240215,1\n20240310,2\n20240229,4\n"
_ORDERS = (
    "id,created,total\n1,2026-01-15T12:00:00+01:00,50\n2,2026-07-01T00:30:00+02:00,20\n"
    "3,2026-07-01T09:00:00+02:00,30\n"
)
_BY_MONTH = "SELECT strftime('%Y-%m', {}) AS m, SUM(total) FROM data GROUP BY m"


@pytest.mark.parametrize(
    ("table", "sql", "why"),
    [
        (
            _SHIFTS,
            'SELECT SUM((julianday("end") - julianday("begin")) * 24) FROM data',
            "Use to_number(begin), which is 8.25 hours for '8:15'",
        ),
        (
            _SHIFTS,
            "SELECT SUM(strftime('%s', d.end) - strftime('%s', d.begin)) / 3600.0 FROM data d",
            "strftime(...) has no value for '8:15'",
        ),
        (
            _SHIFTS,
            "SELECT MIN(datetime(day || ' ' || \"begin\")) FROM data",
            "julianday(to_date(day)) + to_number(begin) / 24.0 for a day with its time",
        ),
        (
            _COMPACT,
            "SELECT SUM(n) FROM data WHERE strftime('%m', day) = '02'",
            "Use to_date(day), which is '2024-02-15' for '20240215'",
        ),
    ],
)
def test_a_row_without_a_value_is_not_left_out(ask: Ask, table: str, sql: str, why: str) -> None:
    """BB-946: a time sheet of three days had 8.5 hours, because 8:15 has no value for SQLite."""
    assert why in ask(table, sql)


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_SHIFTS, 'SELECT SUM(to_number("end") - to_number("begin")) FROM data', "24.75"),
        (
            _SHIFTS,
            'SELECT datetime(MIN(julianday(to_date(day)) + to_number("begin") / 24.0)) FROM data',
            "2026-03-02 08:15:00",
        ),
        (
            _FULL_SHIFTS,
            'SELECT ROUND(SUM((julianday("end") - julianday("begin")) * 24), 2) FROM data',
            "24.75",
        ),
        (_COMPACT, "SELECT SUM(n) FROM data WHERE strftime('%m', to_date(day)) = '02'", "5"),
        (_COMPACT, "SELECT COUNT(*) FROM data WHERE date(day) IS NULL", "3"),
        ("day,n\n2026-02-28,1\nTBD,2\n", "SELECT strftime('%m', day) FROM data", "02 / "),
        ("room,n\n12a,1\n3,2\n", "SELECT COUNT(date(room)) FROM data", "1"),
    ],
)
def test_what_sqlite_reads_is_answered(ask: Ask, table: str, sql: str, rows: str) -> None:
    assert ask(table, sql) == rows


@pytest.mark.parametrize("time", ["created", "to_date(created)"])
def test_an_order_at_night_stays_in_its_month(ask: Ask, time: str) -> None:
    """BB-947: an order from 1 July at 0:30 counted for June, because that is the time in UTC."""
    refused = ask(_ORDERS, _BY_MONTH.format(time))

    assert "The times in created are in different zones (+01:00, +02:00)" in refused
    written = _BY_MONTH.format("substr(to_date(created), 1, 19)")
    assert ask(_ORDERS, written).startswith("2026-01 | 50 / 2026-07 | 50")
    in_utc = ask(_ORDERS, _BY_MONTH.format("to_date(created), '+0 hours'"))
    assert in_utc.startswith("2026-01 | 50 / 2026-06 | 20 / 2026-07 | 30")


def test_zones_that_change_nothing_are_no_reason_to_refuse(ask: Ask) -> None:
    sql = "SELECT strftime('%Y', created) AS y, SUM(total) FROM data GROUP BY y"

    assert ask(_ORDERS, sql) == "2026 | 100"
