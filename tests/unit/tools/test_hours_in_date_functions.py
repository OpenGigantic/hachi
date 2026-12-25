"""BB-1029: SQLite took 8.17 hours for a day in the year 4713 before Christ."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_TRAINS = "Train,Departs,Days\nA,08.10,1\nB,09.05,2\nC,10.12,3\nD,12.05,4\n"
_HOURS = "to_number(Departs, 'h:mm')"


@pytest.mark.parametrize(
    ("sql", "advice", "rows"),
    [
        (
            f"SELECT Train FROM data WHERE strftime('%H', {_HOURS}) = '09'",
            f"strftime('%H', ({_HOURS}) * 3600, 'unixepoch')",
            "B",
        ),
        (
            f"SELECT time({_HOURS}) FROM data",
            f"time(({_HOURS}) * 3600, 'unixepoch')",
            "08:10:00 / 09:05:00 / 10:12:00 / 12:05:00",
        ),
        (
            f"SELECT time({_HOURS}, '+30 minutes') FROM data WHERE Train = 'A'",
            f"time(({_HOURS}) * 3600, 'unixepoch', '+30 minutes')",
            "08:40:00",
        ),
        (
            f"WITH t AS (SELECT Train, {_HOURS} AS h FROM data) "
            "SELECT time(h) FROM t WHERE Train = 'D'",
            "time((h) * 3600, 'unixepoch')",
            "12:05:00",
        ),
    ],
)
def test_hours_are_no_day(ask: Ask, sql: str, advice: str, rows: str) -> None:
    function = advice.partition("(")[0]
    start = sql.index(f"{function}(")
    end = start + len(advice.replace("(h)", "h").replace(f"({_HOURS})", _HOURS))
    end -= len(" * 3600, 'unixepoch'")

    assert f"Write {advice}, or calculate with the hours alone." in ask(_TRAINS, sql)
    assert ask(_TRAINS, sql[:start] + advice + sql[end:]) == rows


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (f"SELECT time({_HOURS} * 3600, 'unixepoch') FROM data WHERE Train = 'B'", "09:05:00"),
        (f"SELECT CAST({_HOURS} AS INTEGER) FROM data WHERE Train = 'B'", "9"),
        ("SELECT date(2460000.5 + to_number(Days)) FROM data LIMIT 1", "2023-02-26"),
        ("SELECT date('2025-01-01', to_number(Days) || ' days') FROM data LIMIT 1", "2025-01-02"),
        ("SELECT date(to_number(Days) * 86400, 'unixepoch') FROM data LIMIT 1", "1970-01-02"),
    ],
)
def test_other_numbers_in_date_functions_are_answered(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_TRAINS, sql) == rows
