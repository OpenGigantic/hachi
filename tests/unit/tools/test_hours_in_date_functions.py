"""BB-1029: the advice for 8:10 led to a time of 16:00."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_POINTS = "Train,Departs\nA,08.10\nB,09.05\nC,10.12\nD,12.05\n"
_COLONS = "Train,Departs\nA,8:10\nB,9:05\nC,10:12\nD,12:05\n"


@pytest.mark.parametrize("table", [_POINTS, _COLONS])
@pytest.mark.parametrize(
    ("sql", "function"),
    [
        ("SELECT Train FROM data WHERE strftime('%H', Departs) = '09'", "strftime"),
        ("SELECT time(Departs) FROM data", "time"),
    ],
)
def test_the_advice_leaves_the_date_function_out(
    ask: Ask, table: str, sql: str, function: str
) -> None:
    refused = ask(table, sql)

    assert "Use to_number(Departs" in refused
    assert f"Leave out {function}(...) then, because it takes a number for a day." in refused


def test_hours_that_are_the_whole_date_leave_the_function_out(ask: Ask) -> None:
    refused = ask(_POINTS, "SELECT Train, time(to_number(Departs)) FROM data")

    assert "Leave out time(...) then" in refused


@pytest.mark.parametrize(
    "asked", ["AVG(Departs)", "time(to_number(Departs) / 24.0 + 0.5)", "to_number(Departs)"]
)
def test_other_advice_about_times_names_no_date_function(ask: Ask, asked: str) -> None:
    refused = ask(_POINTS, f"SELECT {asked} FROM data")

    assert "Use to_number(Departs, 'h:mm')" in refused
    assert "Leave out" not in refused


def test_parts_of_a_day_are_answered(ask: Ask) -> None:
    table = "Name,Start,Pause\nAnna,8:10,45 min\nBen,7:30,30 min\n"

    assert ask(table, "SELECT time(AVG(to_number(Start)) / 24.0 + 0.5) FROM data") == "07:50:00"


@pytest.mark.parametrize(
    ("cells", "beside"), [("8.15 7.45 9.30 6.45", "End"), ("08.12 07.43 09.26 16.55", "Note")]
)
@pytest.mark.parametrize(
    "together", ["Day || ' ' || Start", "date(Day) || 'T' || Start", "'2026-02-28 ' || Start"]
)
def test_a_day_with_a_pointed_time_is_no_silent_gap(
    ask: Ask, cells: str, beside: str, together: str
) -> None:
    """BB-1045: each row was empty."""
    starts = cells.split()
    table = f"Day,Start,{beside}\n" + "".join(
        f"2026-01-1{n},{at},{at}\n" for n, at in enumerate(starts)
    )

    refused = ask(table, f"SELECT datetime({together}) FROM data")

    assert "Use to_number(Start, 'h:mm')." in refused
    if "Day" in together:
        better = "julianday(to_date(Day)) + to_number(Start, 'h:mm') / 24.0"
        assert f"Or keep it, with {better} for a day with its time." in refused
        rows = ask(table, f"SELECT datetime({better}) FROM data").split(" / ")
        clocks = [f"{float(start):05.2f}".replace(".", ":") for start in starts]
        assert rows == [f"2026-01-1{n} {clock}:00" for n, clock in enumerate(clocks)]
