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


def _write(name: str, cells: str) -> str:
    return f"id;{name}\n" + "".join(f"{n};{cell}\n" for n, cell in enumerate(cells.split("|")))


@pytest.mark.parametrize(
    ("name", "cells", "total"),
    [
        ("dauer", "7.50 h|8.25 h|8.00 h", "23.75"),
        ("hours", "0.50 hrs|1.25 hrs", "1.75"),
        ("Std", "7.30 h|8.15 h", "15.45"),
        ("time", "9.58|10.15|10.05", "29.78"),
        ("lap time", "1.45|1.52", "2.97"),
        ("Zeit", "7.50|8.25|1.15", "16.9"),
        ("open", "12.45|12.30|13.05", "37.8"),
        ("start_price", "12.45|12.35|13.05", "37.85"),
        ("end balance", "12.45|12.35", "24.8"),
        ("start", "0.15|0.35", "0.5"),
        ("beginn", "7.30|x|8.15", "15.45"),
        ("code", "01.10|02.20|03.35", "6.65"),
        ("dosis", "07.50|08.25", "15.75"),
        ("price", "7.30|15.15|8.00", "30.45"),
    ],
)
def test_other_numbers_stay_numbers(ask: Ask, name: str, cells: str, total: str) -> None:
    """Hours, prices, and seconds look like times, too."""
    answer = ask(_write(name, cells), f'SELECT SUM(to_number("{name}")) FROM data')

    assert answer.split(" ")[0] == total


def test_the_ends_of_a_range_stay_numbers(ask: Ask) -> None:
    table = "item,from,to\nA,7.30,9.15\nB,15.15,20.45\n"

    assert ask(table, 'SELECT SUM("to" - "from") FROM data') == "7.15"


@pytest.mark.parametrize(
    ("name", "cells"),
    [
        ("beginn", "7.30 Uhr||8.00 Uhr|9.15 Uhr"),
        ("beginn", "07.30|-|08.00|09.15"),
        ("beginn", "07.30|off|08.00|09.15"),
        ("beginn", "7.30 Uhr|frei|8 Uhr|9.15 Uhr"),
        ("Termin", "7.30 Uhr|8 Uhr|9.15 Uhr"),
        ("begin", "7:30|8.00|9.15"),
        ("start", "7.30 h|8.00 h|9.15 h"),
        ("mulai", "07.30 WIB|08.00 WIB|09.15 WIB"),
        ("Shift start", "07.30|08.00|09.15"),
        ("time", "7.30am|8.00am|9.15am"),
    ],
)
def test_gaps_and_words_among_times(ask: Ask, name: str, cells: str) -> None:
    table = _write(name, cells)

    assert ask(table, f'SELECT SUM(to_number("{name}")) FROM data').split(" ")[0] == "24.75"
    late = f'SELECT COUNT(*) FROM data WHERE to_number("{name}") >= 8'
    assert ask(table, late).split(" ")[0] == "2"
