"""BB-959: 7.30 Uhr is half past seven, and not 18 minutes after seven."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_HOURS = "SELECT SUM(to_number(ende) - to_number(beginn)) FROM data"
_GERMAN = "tag;beginn;ende\n1;7.30 Uhr;15.15 Uhr\n2;8.00 Uhr;16.45 Uhr\n3;10.15 Uhr;18.00 Uhr\n"
_BARE = _GERMAN.replace(" Uhr", "")
_PADDED = _BARE.replace(";7.30", ";07.30").replace(";8.00", ";08.00")
_BY_FORM = {
    "with a word": _GERMAN,
    "with a colon and a word": _GERMAN.replace(".", ":"),
    "with a zero in front": _PADDED,
    "by the names of the columns": _BARE,
    "with an h": _BARE.replace(".", "h"),
    "in English": "tag,beginn,ende\n1,7.30am,3.15pm\n2,8.00am,4.45pm\n3,10.15am,6.00pm\n",
}


@pytest.mark.parametrize("table", _BY_FORM.values(), ids=_BY_FORM)
def test_the_hours_of_a_time_sheet(ask: Ask, table: str) -> None:
    """They were 24.15 instead of 24.25, with the advice that 7.30 Uhr is 7.3."""
    assert ask(table, _HOURS) == "24.25"
    assert ask(table, "SELECT tag FROM data ORDER BY beginn DESC") == "3 / 2 / 1"
    assert ask(table, "SELECT tag FROM data WHERE to_number(ende) > 16.5") == "2 / 3"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT tag FROM data WHERE beginn = '07.30'",
        "SELECT tag FROM data WHERE beginn LIKE '07.%'",
        "SELECT SUM(split_part(beginn, '.', 1) * 60 + split_part(beginn, '.', 2)) FROM data",
    ],
)
def test_a_point_in_the_question_is_corrected(ask: Ask, sql: str) -> None:
    """The table has a colon there, so such a question would find nothing."""
    assert "The times in beginn have a colon in this table" in ask(_PADDED, sql)
    assert not ask(_PADDED, sql.replace(".", ":")).startswith("Error")


def test_a_point_that_the_question_replaces_does_no_harm(ask: Ask) -> None:
    sql = "SELECT SUM(to_number(replace(ende, '.', ':'))) FROM data"

    assert ask(_PADDED, sql) == "50"


@pytest.mark.parametrize(
    ("table", "total"),
    [
        ("item,price\nA,7.30\nB,15.15\nC,8.00\n", "30.45"),
        ("item,from,to\nA,7.30,9.15\nB,15.15,20.45\n", "22.45"),
        ("task,time\nA,7.30\nB,1.75\nC,8.00\n", "17.05"),
        ("task,time\nA,7.50\nB,1.25\nC,8.00\n", "16.75"),
        ("run,time\nA,7.3\nB,15.15\n", "22.45"),
        ("code,start\nA,7.30\nB,x\n", "7.3"),
    ],
)
def test_other_numbers_stay_numbers(ask: Ask, table: str, total: str) -> None:
    name = table.split("\n", 1)[0].split(",")[1]
    answer = ask(table, f'SELECT SUM(to_number("{name}")) FROM data')

    assert answer.split(" / ")[0] == total
