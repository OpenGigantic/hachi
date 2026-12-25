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
