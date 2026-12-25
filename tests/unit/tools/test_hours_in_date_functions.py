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


def test_other_advice_about_times_names_no_date_function(ask: Ask) -> None:
    refused = ask(_POINTS, "SELECT AVG(Departs) FROM data")

    assert "Use to_number(Departs, 'h:mm')" in refused
    assert "Leave out" not in refused


def test_parts_of_a_day_are_answered(ask: Ask) -> None:
    table = "Name,Start,Pause\nAnna,8:10,45 min\nBen,7:30,30 min\n"

    assert ask(table, "SELECT time(AVG(to_number(Start)) / 24.0 + 0.5) FROM data") == "07:50:00"
