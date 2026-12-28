"""BB-1001: 08.30 was a text with a point, and strftime found nothing in it."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from hachi.tools._amounts import AmountReader

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_PLAN = (
    "Name;Beginn;Ende\nTim;08.30;17.20\nUte;08.15;16.45\nIda;07.05;13.00\nJan;09.40;17.35\n"
    "Max;08.00;12.30\n"
)
_ROOMS = "Name;Beginn\nA;9.00\nB;8.15\nC;7.30\nD;10.45\nE;8.40\n"
_SHIFTS = "Name;Beginn;Ende\nA;7.30;16.00\nB;8.15;16.30\nC;9.00;17.45\nD;6.45;15.15\n"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT COUNT(*) FROM data WHERE strftime('%H', Beginn) = '08'", "3"),
        ("SELECT Name FROM data WHERE time(Ende) >= '15:00' ORDER BY Name", "Jan / Tim / Ute"),
        ("SELECT Name FROM data WHERE Beginn <= '08:15' ORDER BY Name", "Ida / Max / Ute"),
        ("SELECT Name FROM data WHERE Beginn < '09:40' AND Ende > '16:00'", "Tim / Ute"),
        ("SELECT Name FROM data WHERE Beginn BETWEEN '08:10' AND '08:40'", "Tim / Ute"),
        ("SELECT Name FROM data WHERE Beginn IN (8, 9.5)", "Max"),
        ("SELECT Name || ' ' || Ende FROM data LIMIT 1", "Tim 17:20"),
        ("SELECT REPLACE(CAST(Ende AS TEXT), '.', ':') FROM data LIMIT 1", "17:20"),
        ("SELECT CAST(substr(Ende, 1, 2) AS INT) * 60 FROM data LIMIT 1", "1020"),
        (
            "SELECT ROUND((julianday(REPLACE(Ende, '.', ':')) - "
            "julianday(REPLACE(Beginn, '.', ':'))) * 24, 2) FROM data LIMIT 2",
            "8.83 / 8.5",
        ),
        ("SELECT Name FROM data WHERE to_number(Ende) - to_number(Beginn) = 8.5", "Ute"),
        ("SELECT COUNT(DISTINCT to_number(Ende) - to_number(Beginn)) FROM data", "5"),
    ],
)
def test_a_time_with_a_zero_in_front_has_a_colon(ask: Ask, sql: str, rows: str) -> None:
    """No other number looks like that: 08.30 below the name of a beginning."""
    assert ask(_PLAN, sql) == rows


@pytest.mark.parametrize(
    ("condition", "advice", "better", "names"),
    [
        ("Beginn = '08.30'", "Write '08:30'", "Beginn = '08:30'", "Tim"),
        ("Beginn > 8.30", "or '08:30' beside", "Beginn > '08:30'", "Jan"),
        ("Beginn > 8.30", "Write 8.5", "Beginn > 8.5", "Jan"),
        ("8.15 < Beginn", "or '08:15' beside", "'08:15' < Beginn", "Tim / Jan"),
        (
            "to_number(Ende) > 17.20",
            "Write to_number('17:20', 'h:mm')",
            "to_number(Ende) > to_number('17:20', 'h:mm')",
            "Jan",
        ),
        (
            "Ende = 17.35",
            "Write to_number('17:35', 'h:mm')",
            "Ende = to_number('17:35', 'h:mm')",
            "Jan",
        ),
        (
            "to_number(Ende) = '17:35'",
            "Write to_number('17:35') there",
            "to_number(Ende) = to_number('17:35')",
            "Jan",
        ),
        ("Beginn LIKE '%.30'", "Write ':' there", "Beginn LIKE '%:30'", "Tim"),
        (
            "split_part(Beginn, '.', 2) = '30'",
            "Write ':' there",
            "split_part(Beginn, ':', 2) = '30'",
            "Tim",
        ),
    ],
)
def test_a_point_in_the_question_is_asked_about(
    ask: Ask, condition: str, advice: str, better: str, names: str
) -> None:
    assert advice in ask(_PLAN, f"SELECT Name FROM data WHERE {condition}")
    assert ask(_PLAN, f"SELECT Name FROM data WHERE {better}") == names


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        ("Lane,Start,Finish\n1,0.15,09.58\n2,0.17,10.02\n", "MAX(Finish)", "10.02"),
        ("Lauf;Start;Finish\n1;0.15;09.55\n2;0.17;10.05\n", "MAX(Finish)", "10.05"),
        ("Time;Open;Close\n09.30;10.15;10.40\n10.00;11.20;11.05\n", "MAX(Close)", "11.05"),
        ("Time;Price\n09.30;10.15\n10.00;11.20\n", "SUM(Price)", "21.35"),
        ("Projekt;Von;Bis\nA;01.05;14.10\nB;08.10;22.10\n", "COUNT(Von)", "2"),
        ("Projekt;Von;Bis\nA;01.05;14.10\nB;08.10;22.10\n", "MAX(Bis)", "22.1"),
    ],
)
def test_other_numbers_get_no_colon(ask: Ask, table: str, sql: str, rows: str) -> None:
    """Seconds, prices beside a time, and days of a month look almost the same."""
    assert ask(table, f"SELECT {sql} FROM data") == rows


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT Name FROM data WHERE to_number(Ende) - to_number(Beginn) = 8.5",
        "SELECT Name FROM data WHERE Ende - Beginn = 8.5",
        "SELECT COUNT(DISTINCT Ende - Beginn) FROM data",
    ],
)
def test_a_shift_of_exactly_these_hours_is_asked_for(ask: Ask, sql: str) -> None:
    """In the copy, 16.00 less 7.30 was a little more than 8.5, so it found nothing either."""
    assert "'h:mm') for the hours" in ask(_SHIFTS, sql)
    better = "SELECT Name FROM data WHERE to_number(Ende, 'h:mm') - to_number(Beginn, 'h:mm') = 8.5"
    assert ask(_SHIFTS, better) == "A / D"


@pytest.mark.parametrize(
    ("cells", "sql", "rows"),
    [
        ("7.5|8.25|6.5", "SELECT SUM(to_number(Hours, 'h:mm')) FROM data", "22.25"),
        ("7.75|8", "SELECT SUM(to_number(Hours, 'h:mm')) FROM data", "15.75"),
        ("7.30|8.20", "SELECT SUM(to_number(Hours, 'h:mm')) FROM data", "15.8333333333333"),
        (
            "7:45|7:45",
            "SELECT to_number(total, 'h:mm') FROM "
            "(SELECT SUM(to_number(Hours, 'h:mm')) AS total FROM data)",
            "15.5",
        ),
    ],
)
def test_a_number_of_hours_is_no_time(ask: Ask, cells: str, sql: str, rows: str) -> None:
    """15.5 counted as 15:50, and 7.5 beside 8.25 as 7:50."""
    table = "Name;Hours\n" + "".join(f"A;{cell}\n" for cell in cells.split("|"))

    assert ask(table, sql) == rows


@pytest.mark.parametrize(("pattern", "name"), [("%.30", "C"), ("9.%", "A")])
def test_the_text_of_a_number_has_no_zero_at_its_end(ask: Ask, pattern: str, name: str) -> None:
    """The text of 7.30 is 7.3, and that of 9.00 is 9."""
    table = _ROOMS.replace("8.40", "8.45")
    refused = ask(table, f"SELECT COUNT(*) FROM data WHERE Beginn LIKE '{pattern}'")

    assert "Write printf('%.2f', Beginn) in place of Beginn" in refused
    better = f"SELECT Name FROM data WHERE printf('%.2f', Beginn) LIKE '{pattern}'"
    assert ask(table, better) == name
    assert ask(table, "SELECT COUNT(*) FROM data WHERE Beginn LIKE '%.15'") == "1"


@pytest.mark.parametrize(
    "table",
    [
        "Name;Von;Bis\nA;08.12;16.07\nB;07.58;15.31\nC;08.33;17.02\n",
        "Name;In;Out\nA;8.12 Uhr;16.07 Uhr\nB;7.58 Uhr;15.31 Uhr\nC;8.33 Uhr;17.02 Uhr\n",
    ],
    ids=["a pair with zeros in front", "a word"],
)
def test_odd_minutes_are_certain_times_too(ask: Ask, table: str) -> None:
    head = table.partition("\n")[0].split(";")
    begin, end = (f'"{name}"' for name in head[1:])

    assert ask(table, f"SELECT Name FROM data WHERE {end} > '16:00' ORDER BY {end}") == "A / C"
    hours = f"SELECT ROUND(SUM(to_number({end}) - to_number({begin})), 2) FROM data"
    assert ask(table, hours) == "23.95"
    assert "Error" not in ask(table, hours) and "'h:mm'" not in ask(table, hours)


def test_a_name_with_a_function_in_it_is_a_name(ask: Ask, caplog: pytest.LogCaptureFixture) -> None:
    """The check read time(days) in "Lead time (days)", so it couldn't check the question."""
    table = "Name;Beginn;Ende;Lead time (days);days\n"
    table += "A;7.30;16.15;3;1\nB;8.15;17.00;2;1\nC;9.45;18.30;4;1\nD;6.00;14.45;1;1\n"
    sql = 'SELECT Name FROM data WHERE Beginn > 7 ORDER BY "Lead time (days)"'

    assert ask(table, sql) == "B / A / C"
    assert not caplog.records


def test_the_hour_of_a_number_is_asked_for(ask: Ask) -> None:
    """strftime('%H', 8.45) reads a day, so no row had the hour 08."""
    table = "Name;From;To\nA;1.45;4.45\nB;8.45;15.30\nC;11.30;19.15\nD;0.00;8.15\n"

    refused = ask(table, """SELECT Name FROM data WHERE strftime('%H', "From") = '08'""")

    assert "'h:mm') for the hours" in refused


@pytest.mark.parametrize("other", ["to_number(Beginn)", "to_number(Beginn, 'h:mm')"])
def test_the_exact_length_of_a_certain_time_is_found(ask: Ask, other: str) -> None:
    table = "Name;Beginn;Ende\nA;07.15;15.00\nB;09.15;18.00\nC;06.30;13.45\n"

    sql = f"SELECT Name FROM data WHERE to_number(Ende) - {other} = 7.25"
    assert ask(table, sql) == "C"


def test_a_time_equals_its_number_with_the_digits_of_each_sqlite() -> None:
    """BB-1065: SQLite before 3.53 writes a number with 15 digits beside a column of texts."""
    amounts = AmountReader()

    assert amounts.compare("17:35", "17.5833333333333") == 0
    assert amounts.compare("17:35", "17.583333333333332") == 0
    assert amounts.compare("17:35", "17.5833333333334") < 0


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("1234567890123456", "1234567890123457"),
        ("9007199254740991", "9007199254740990"),
        ("12345678901234.56", "12345678901234.57"),
    ],
)
def test_long_numbers_that_differ_at_their_end_stay_apart(ask: Ask, one: str, other: str) -> None:
    """BB-1065: with 15 digits of each number, two of them counted as one."""
    table = f"name;amount\nA;{one}\nB;{other}\nC;$5.00\nD;$7.00\n"

    assert ask(table, "SELECT COUNT(DISTINCT amount) FROM data") == "4"
    assert ask(table, f"SELECT name FROM data WHERE amount = '{one}'") == "A"
