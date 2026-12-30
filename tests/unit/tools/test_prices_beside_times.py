"""BB-1050: a price from 12.50 to 18.20 was read as a time, because the file also has times."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_LOTS = (
    "Lot,Start time,End time,Start price,End price\nLamp,9:00,9:20,12.50,18.20\n"
    "Vase,9.30,9:45,8.00,15.50\nChair,10:00,10.25,5.20,9.40\n"
)
_TRIPS = (
    "Trip,Start,End,Start km,End km,Lead time\nA,8:10,8.40,2.50,12.50,2.50\n"
    "B,9.20,9:55,1.40,8.20,1.40\nC,7:45,8:30,3.10,9.40,3.10\n"
)
_SHOPS = "Shop,Open,Close,Stop\nA,8:00,17.30,0.50\nB,9.30,18:00,1.00\nC,8:30,16:30,0.25\n"


@pytest.mark.parametrize(
    ("table", "sql", "total"),
    [
        (_LOTS, 'SUM(to_number("End price") - to_number("Start price"))', "17.4"),
        (_LOTS, 'SUM("End price")', "43.1"),
        (_TRIPS, 'SUM(to_number("End km") - to_number("Start km"))', "23.1"),
        (_TRIPS, 'SUM(to_number("Lead time"))', "7"),
        (_SHOPS, "SUM(to_number(Stop))", "1.75"),
    ],
)
def test_a_price_beside_times_stays_a_price(ask: Ask, table: str, sql: str, total: str) -> None:
    assert ask(table, f"SELECT ROUND({sql}, 2) FROM data") == total


def test_the_times_beside_the_prices_are_still_times(ask: Ask) -> None:
    sql = 'SELECT ROUND(SUM(to_number("End time") - to_number("Start time")), 4) FROM data'

    assert ask(_LOTS, sql) == "1"
