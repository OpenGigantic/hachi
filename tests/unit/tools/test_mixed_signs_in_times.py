"""BB-1044: 7.20 counted as 7.2 hours beside 8:10, and a sum of shifts was off by minutes."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_ROWS = "Anna,8:10,16:40|Ben,7.20,15:05|Cem,9:05,17.35|Dora,6:50,14:20|Eli,10:15,18.25"
_SHIFTS = "Name,{},{}\n" + _ROWS.replace("|", "\n")


@pytest.mark.parametrize(
    "names", [("Von", "Bis"), ("From", "To"), ("Open", "Close"), ("Beginn", "Ende")]
)
def test_a_point_beside_a_colon_is_read_like_it(ask: Ask, names: tuple[str, str]) -> None:
    begin, end = (f'"{name}"' for name in names)
    table = _SHIFTS.format(*names)
    hours = f"SELECT ROUND(SUM(to_number({end}) - to_number({begin})), 2) FROM data"

    assert ask(table, hours) == "40.42"
    assert ask(table, f"SELECT Name FROM data WHERE {begin} < '7:30' ORDER BY Name") == "Ben / Dora"


def test_a_price_with_a_point_stays_one(ask: Ask) -> None:
    table = "Item,From,Price\nTea,8:10,7.20\nRice,9:05,8.45\nSalt,7.20,1.10\n"

    assert ask(table, "SELECT SUM(Price) FROM data") == "16.75"


def test_the_form_of_a_time_can_be_named(ask: Ask) -> None:
    """BB-1048: the second answer took 9.5 hours for ten to ten."""
    table = "Name,Start,Pay\nFay,5.45,11.30\nGus,9:30,12.50\nFay,12:10,9.50\nDora,12.25,8.25\n"

    for hours in ("to_number(Start)", "to_number(Start, 'h:mm')"):
        assert ask(table, f"SELECT Name, {hours} FROM data").startswith("Fay | 5.75 / Gus | 9.5 / ")
        assert ask(table, f"SELECT Name FROM data ORDER BY {hours} DESC LIMIT 1") == "Dora"


def test_a_wage_with_the_number_of_a_time_is_no_time(ask: Ask) -> None:
    """BB-1048: 11,50 is a wage here, and the number of hours of 11:30."""
    table = "Name;Pay;Start\nFay;11,50;08.15\nGus;12,25;11.30\nDora;8,25;12.15\n"

    rows = ask(table, "SELECT Name, to_number(Start, 'h:mm') FROM data")

    assert rows == "Fay | 8.25 / Gus | 11.5 / Dora | 12.25"
