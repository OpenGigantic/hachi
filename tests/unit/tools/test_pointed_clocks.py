"""BB-959: 7.30 Uhr is half past seven, and 7.30 alone can be a time or a number."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_HOURS = "SELECT SUM(to_number(ende) - to_number(beginn)) FROM data"
_IN_HOURS = "SELECT SUM(to_number(ende, 'h:mm') - to_number(beginn, 'h:mm')) FROM data"
_GERMAN = "tag;beginn;ende\n1;7.30 Uhr;15.15 Uhr\n2;8.00 Uhr;16.45 Uhr\n3;10.15 Uhr;18.00 Uhr\n"
_BARE = _GERMAN.replace(" Uhr", "")
_PADDED = _BARE.replace(";7.30", ";07.30").replace(";8.00", ";08.00")
_WITH_A_WORD = {
    "with a point": _GERMAN,
    "with a colon": _GERMAN.replace(".", ":"),
    "with an h": _BARE.replace(".", "h"),
    "in English": "tag,beginn,ende\n1,7.30am,3.15pm\n2,8.00am,4.45pm\n3,10.15am,6.00pm\n",
    "in one of two columns": _GERMAN.replace("15 Uhr", "15").replace("45 Uhr", "45"),
    "with a zero in front": _PADDED,
}
_ALONE = {
    "without a zero in front": _BARE,
    "with an h that can be a unit": _GERMAN.replace("Uhr", "h"),
}
_ASKS_BACK = "seems to have times"


@pytest.mark.parametrize("table", _WITH_A_WORD.values(), ids=_WITH_A_WORD)
def test_a_certain_time_is_read(ask: Ask, table: str) -> None:
    """They were 24.15 hours instead of 24.25, with the advice that 7.30 Uhr is 7.3."""
    assert ask(table, _HOURS) == "24.25"
    assert ask(table, "SELECT tag FROM data ORDER BY beginn DESC") == "3 / 2 / 1"
    assert ask(table, "SELECT tag FROM data WHERE to_number(ende) > 16.5") == "2 / 3"


@pytest.mark.parametrize("table", _ALONE.values(), ids=_ALONE)
def test_a_question_says_whether_these_are_times(ask: Ask, table: str) -> None:
    refused = ask(table, _HOURS)

    assert _ASKS_BACK in refused
    assert "'h:mm') for the hours" in refused
    assert ask(table, _IN_HOURS) == "24.25"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT ende - beginn FROM data",
        "SELECT AVG(beginn) FROM data",
        "WITH t AS (SELECT beginn AS b, ende AS e FROM data) SELECT SUM(e - b) FROM t",
        "SELECT split_part(ende, '.', 2) FROM data",
        "WITH t(b, e) AS (SELECT beginn, ende FROM data) SELECT SUM(e - b) FROM t",
        "SELECT SUM(ROUND(ende, 2) - ROUND(beginn, 2)) FROM data",
        "SELECT COALESCE(ende, 0) - COALESCE(beginn, 0) FROM data",
        "SELECT SUM(CASE WHEN tag > 1 THEN ende END) FROM data",
        "WITH t AS (SELECT to_number(beginn, 'h:mm') AS b, ende AS e FROM data) "
        "SELECT SUM(e - b) FROM t",
        "SELECT strftime('%H:%M', ende) FROM data",
        "SELECT MIN(time(beginn)) FROM data",
    ],
)
def test_each_way_to_calculate_with_times_is_found(ask: Ask, sql: str) -> None:
    """As a number, 15.30 is 15.3, and its minutes would be 3. As a day, it is 15:36."""
    assert _ASKS_BACK in ask(_BARE, sql)


@pytest.mark.parametrize(
    ("table", "condition", "better", "tags"),
    [
        (_BARE, "beginn < '8:00'", "8.00", "1"),
        (_BARE, "beginn = '7:30'", "7.30", "1"),
        (_BARE, "ende > '15:30'", "15.30", "2 / 3"),
        (_BARE, "'08:00' <= beginn", "8.00", "2 / 3"),
        (_BARE, "beginn IN ('07:30')", "7.30", "1"),
        (_PADDED, "beginn = '7.30'", "'07:30'", "1"),
        (_GERMAN, "beginn = '7.30'", "'7:30 Uhr'", "1"),
        (_GERMAN, "beginn > '7.30'", "'7:30 Uhr'", "2 / 3"),
        (_WITH_A_WORD["in English"], "ende = '16.45'", "'4:45pm'", "2"),
    ],
)
def test_a_time_in_another_form_is_compared(
    ask: Ask, table: str, condition: str, better: str, tags: str
) -> None:
    """Every shift began before '8:00', because SQLite puts each number before each text."""
    asked = re.search(r"'[^']+'", condition)
    refused = ask(table, f"SELECT tag FROM data WHERE {condition}")

    assert asked
    assert f"Write {better} there" in refused
    assert ask(table, f"SELECT tag FROM data WHERE {condition.replace(asked[0], better)}") == tags


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT tag FROM data ORDER BY beginn, tag", "1 / 2 / 4 / 3"),
        ("SELECT tag FROM data WHERE beginn < '7.45 Uhr'", "1 / 2"),
        ("SELECT SUM(to_number(beginn)) FROM data", "30.75"),
    ],
)
def test_a_word_in_some_cells_counts_for_all(ask: Ask, sql: str, rows: str) -> None:
    """7.45 came before 7.30 Uhr, which counts as 7.5."""
    table = "tag;beginn\n1;7.30 Uhr\n2;7.30\n3;8.00 Uhr\n4;7.45\n"

    assert ask(table, sql) == rows
    by_hours = "SELECT tag FROM data ORDER BY to_number(beginn, 'h:mm'), tag"
    assert ask(table, by_hours) == "1 / 2 / 4 / 3"
    assert ask(table, "SELECT SUM(to_number(beginn, 'h:mm')) FROM data") == "30.75"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT REPLACE(beginn, '.', ':') FROM data WHERE tag = 1", "7:30 Uhr"),
        ("SELECT SUBSTR(beginn, 1, INSTR(beginn, ' ') - 1) FROM data WHERE tag < 3", "7:30 / 8:00"),
        ("SELECT tag FROM data WHERE to_number(ende) - to_number(beginn) > 7.40", "1 / 2 / 3"),
        ("SELECT tag FROM data WHERE CASE WHEN beginn < 9.30 THEN 1 END = 1", "1 / 2"),
    ],
)
def test_a_question_that_is_right_with_a_word_is_answered(ask: Ask, sql: str, rows: str) -> None:
    """The check asked back for 7.40 hours, and for a text without its word."""
    assert ask(_GERMAN, sql) == rows


def test_the_letters_of_a_time_are_read(ask: Ask) -> None:
    """07.30 is 07:30 in the table, but 7.30 is a number there, and its letters are 7.3."""
    sql = "SELECT REPLACE(beginn, '.', ':') FROM data"

    assert ask(_PADDED, sql) == "07:30 / 08:00 / 10:15"
    assert _ASKS_BACK in ask(_BARE, sql)


def test_a_time_is_compared_with_the_planned_one(ask: Ask) -> None:
    table = "Train;Departure;Actual departure\n1;06.05;06.09\n2;07.35;07.35\n3;16.20;16.31\n"

    late = 'SELECT Train FROM data WHERE "Actual departure" > Departure'
    assert ask(table, late) == "1 / 3"
    planned = "SELECT Train FROM data WHERE Departure = {}"
    assert "or '16:20' beside the column" in ask(table, planned.format("16.20"))
    assert "Write '16:20' there" in ask(table, planned.format("'16.20'"))
    assert ask(table, planned.format("'16:20'")) == "3"
    as_number = "SELECT Train FROM data WHERE CAST(Departure AS REAL) > 7.35"
    assert "Use to_number(Departure)" in ask(table, as_number)


def test_a_column_can_be_called_end(ask: Ask) -> None:
    """In SQL, the word also closes a CASE."""
    table = _BARE.replace("ende", "end")

    refused = ask(table, "SELECT CASE WHEN end > '15:30' THEN 1 END FROM data")
    assert "Write 15.30 there" in refused
    assert ask(table, "SELECT tag FROM data WHERE CASE WHEN end > 15.30 THEN 1 END = 1") == "2 / 3"


@pytest.mark.parametrize(
    ("table", "sql"),
    [
        ("zug;abfahrt\n1;8.05\n2;10.20\n3;6.40\n", "SELECT AVG(abfahrt) FROM data"),
        ("tag;von;bis\n1;6.00;13.00\n2;10.00;21.00\n3;5.30;18.15\n", "SELECT bis - von FROM data"),
        ("tag;time\n1;7.05\n2;7.20\n3;9.40\n", "SELECT tag FROM data WHERE time < '7:15'"),
    ],
    ids=["a departure", "one column with quarters", "a time in the question"],
)
def test_few_cells_can_be_enough(ask: Ask, table: str, sql: str) -> None:
    assert ask(table, sql).startswith("Error")


def test_prices_of_a_day_stay_prices(ask: Ask) -> None:
    """These are 10.30 on average, as times and as prices."""
    table = "day;open;close\n1;10.15;10.30\n2;10.30;10.45\n3;10.45;10.15\n"

    assert ask(table, "SELECT AVG(close) FROM data") == "10.3"
    assert ask(table, "SELECT SUM(close - open) FROM data") == "0"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT tag FROM data WHERE beginn = 7.30", "1"),
        ("SELECT tag FROM data WHERE beginn > 7.30", "2 / 3"),
        ("SELECT tag FROM data WHERE beginn BETWEEN 7.30 AND 8.00", "1 / 2"),
        ("SELECT tag FROM data WHERE beginn <= 7.30 AND ende >= 15.00", "1"),
        ("SELECT tag FROM data ORDER BY beginn DESC LIMIT 1", "3"),
        ("SELECT COUNT(beginn), MAX(ende) FROM data", "3 | 18"),
        ("SELECT tag, beginn FROM data WHERE beginn = 7.30", "1 | 7.3"),
        ("SELECT SUM(to_number(ende, 'h:mm')) FROM data WHERE beginn < 8.00", "15.25"),
        ("SELECT tag FROM data WHERE ende > beginn + 8", "2"),
        ("SELECT COUNT(*) FROM data WHERE to_number(beginn, '.') = 7.30", "1"),
        ("WITH t AS (SELECT COUNT(beginn) AS n FROM data) SELECT n FROM t WHERE n > 2.45", "3"),
        ("SELECT MIN(to_number(beginn, 'h:mm')) FROM data", "7.5"),
        (
            "SELECT e - b FROM (SELECT to_number(beginn, 'h:mm') AS b, "
            "to_number(ende, 'h:mm') AS e FROM data)",
            "7.75 / 8.75 / 7.75",
        ),
    ],
)
def test_times_are_compared_as_the_file_writes_them(ask: Ask, sql: str, rows: str) -> None:
    """The first fix wrote 7:30 into the table, and then 7.30 was before it."""
    assert ask(_BARE, sql) == rows


@pytest.mark.parametrize("condition", ["beginn > 7.30", "to_number(beginn) BETWEEN 7 AND 7.30"])
def test_a_number_beside_hours_is_no_time(ask: Ask, condition: str) -> None:
    refused = ask(_GERMAN, f"SELECT tag FROM data WHERE {condition}")

    assert "so 7.30 is 7.5 there" in refused
    assert ask(_GERMAN, "SELECT tag FROM data WHERE beginn > '7.30 Uhr'") == "2 / 3"
    assert ask(_GERMAN, "SELECT tag FROM data WHERE to_number(beginn) > 7.5") == "2 / 3"
    # From 7.3 and from 7.5 hours on, these are the same rows.
    assert (
        ask(_GERMAN, "SELECT tag FROM data WHERE to_number(beginn) BETWEEN 7.30 AND 9") == "1 / 2"
    )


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


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (
            "Time,Item,In,Out\n09.15,Tea,5.00,\n10.05,Milk,,7.20\n12.10,Menu,12.50,\n",
            'SELECT SUM(to_number("In")), SUM(to_number("Out")) FROM data',
            "17.5 | 7.2",
        ),
        (
            "Time,Open,High,Close\n09.00,5.25,5.35,5.30\n10.00,5.30,5.50,5.40\n",
            "SELECT ROUND(SUM(to_number(High) - to_number(Close)), 2) FROM data",
            "0.15",
        ),
        (
            "item,from,to\nA,7.30,9.15\nB,15.15,20.45\n",
            'SELECT SUM("to" - "from") FROM data',
            "7.15",
        ),
        (
            "Lane,Start,Finish\n1,0.15,09.58\n2,0.14,10.02\n",
            "SELECT AVG(to_number(Finish, '.')) FROM data",
            "9.8",
        ),
    ],
)
def test_money_and_seconds_beside_a_time(ask: Ask, table: str, sql: str, rows: str) -> None:
    """One column of times doesn't make times of the others."""
    assert ask(table, sql) == rows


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
    total = f'SELECT SUM(to_number("{name}")) FROM data'
    if _ASKS_BACK in ask(table, total):
        total = total.replace('")', "\", 'h:mm')")

    assert ask(table, total).split(" ")[0] == "24.75"
