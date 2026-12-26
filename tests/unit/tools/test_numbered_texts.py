"""BB-1117: nothing said that Week 10 came before Week 2, and that Q4 2023 was above Q2 2024."""

from __future__ import annotations

import re

import pytest

from hachi.tools._table_questions import QueryError, Source, ask

_COUNT = re.compile(r"^(?:\([0-9]+ rows?\)|No rows\.)")
_WEEKS = "team,week\na,Week 9\na,Week 10\nb,Week 2\nb,Week 11\n"
_TEAMS = "team,week\nred,Week 8\nred,Week 9\nblue,Week 8\nblue,Week 10\n"
_RUNS = "day,week,km\n1,Week 6,5\n2,Week 7,8\n3,Week 9,4\n4,Week 13,9\n"
_QUARTERS = "quarter,sales\nQ4 2023,1\nQ1 2024,2\nQ3 2024,4\n"
_WITH_A_WORD = "week\nWeek 1\nWeek 2\nWeek 10\nHoliday\n"
_WITH_A_GAP = "week,km\nWeek 1,3\nWeek 2,4\nWeek 10,5\nn/a,1\n"
_FILMS = "film,length\nAlien,1h57\nHeat,2h50\nUp,1h36\n"
_ROOMS = "room\n2H24\n2H23\n1H30\n"
_BINS = "sku,bin\nA1,Bin 9\nA2,Bin 10\nA3,Bin 11\n"
_SKUS = "sku\nA2\nA10\nA1\n"


def _write(cells: tuple[str, ...]) -> str:
    return "\n".join(["name", *(f'"{cell}"' for cell in cells)]) + "\n"


def _ask(table: str, sql: str, **others: str) -> tuple[str, str]:
    """Return the rows of an answer in one line, and the remark below them."""

    def _find(name: str) -> Source | None:
        text = others.get(name.removesuffix(".csv"))
        return Source(text, "csv", (name,)) if text else None

    answer = ask(Source(table, "csv"), sql, _find).split("\n\n", 1)[1]
    *rows, count = answer.splitlines()[1:]
    return " / ".join(rows), _COUNT.sub("", count).strip()


@pytest.mark.parametrize(
    "cells",
    [
        ("Week 1", "Week 2", "Week 10"),
        ("9/20", "12/20", "17/20"),
        ("Step 9", "Step 10", "Step 101"),
        ("Woche 9", "Woche 10"),
        ("Page-9", "Page-10"),
        ("Week 9 2024", "Week 10 2024"),
        ("Q4 2023", "Q1 2024", "Q2 2024"),
        ("Q4/2023", "Q1/2024", "Q2/2024"),
        ("4Q23", "1Q24", "2Q24"),
        ("4. Quartal 2023", "1. Quartal 2024"),
        ("H2 2023", "H1 2024"),
        ("KW 52/2023", "KW 9/2024", "KW 10/2024"),
        ("2023-W52", "2024-W9", "2024-W10"),
        ("A1", "A2", "A10"),
        ("9a", "10a"),
        ("Task #3", "Task #12"),
        ("Room 3", "Room 12"),
        ("DIN 7", "DIN 10"),
        ("7 Oak Ave", "12 Oak Ave"),
    ],
)
def test_the_order_of_letters_gets_a_remark_with_the_one_of_the_numbers(
    cells: tuple[str, ...],
) -> None:
    table = _write(cells[::-1])
    rows, remark = _ask(table, "SELECT name FROM data ORDER BY name")

    assert rows == " / ".join(sorted(cells))
    assert "name was compared letter by letter, so" in remark
    assert remark.endswith("write COLLATE parts behind it: name COLLATE parts.")

    by_number = "SELECT name FROM data ORDER BY name COLLATE parts"
    assert _ask(table, by_number) == (" / ".join(cells), "")
    last = "SELECT MAX(name COLLATE parts) FROM data"
    assert _ask(table, last) == (cells[-1], "")


@pytest.mark.parametrize(
    "cells",
    [
        ("Level -1", "Level -10", "Level -2"),
        ("Grade 1.25", "Grade 1.5"),
        ("Lot 1,200", "Lot 900"),
        ("Room 12", "Room 3", "Room 9", "room 10"),
        ("030/123", "030/99"),
        ("12/20", "17/25", "9/20"),
        ("Q3 2024", "Q5 2023", "Q7 2020"),
        ("W 10-24", "W 9-25"),
        ("11/2023", "5/2024"),
        ("7 G", "9 H"),
        ("Pixel 9", "iPhone 15", "iPhone 8"),
        ("1h36", "1h57", "2h50"),
        ("1 h 30", "2 h 05"),
        ("1H30", "2H23", "2H24"),
        ("H1-20", "H1-30", "H2-10"),
        ("K01", "K02", "K10"),
        ("Holiday", "Party", "Retreat", "Week 10", "Week 2"),
    ],
)
def test_other_texts_with_numbers_are_sorted_without_a_remark(cells: tuple[str, ...]) -> None:
    table = _write(cells[::-1])

    assert _ask(table, "SELECT name FROM data ORDER BY name") == (" / ".join(cells), "")


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_FILMS, "SELECT MAX(length) FROM data", "2h50"),
        (_FILMS, "SELECT MAX(length) FROM data WHERE length LIKE '%h%'", "2h50"),
        (_FILMS, "SELECT film FROM data ORDER BY length DESC LIMIT 1", "Heat"),
        (
            _FILMS,
            "SELECT film, SUBSTR(length, 1, 1) AS h FROM data ORDER BY length DESC LIMIT 1",
            "Heat | 2",
        ),
        (_FILMS, "SELECT film FROM data WHERE length > '2h00'", "Heat"),
        (_ROOMS, "SELECT MAX(room) FROM data", "2H24"),
        (_RUNS, "SELECT SUM(km) FROM data WHERE week BETWEEN 'Week 6' AND 'Week 8'", "13"),
        (_RUNS, "SELECT SUM(km) FROM data WHERE week NOT BETWEEN 'Week 6' AND 'Week 8'", "13"),
        (_RUNS, "SELECT SUM(km) FROM data WHERE week >= 'Week 6' AND week <= 'Week 8'", "13"),
        (_TEAMS, "SELECT team FROM data GROUP BY team HAVING MAX(week) > 'Week 7'", "blue / red"),
        (
            _TEAMS,
            "SELECT CASE WHEN MAX(week) >= 'Week 5' THEN 'late' ELSE 'early' END FROM data "
            "GROUP BY team",
            "late / late",
        ),
        (
            _TEAMS,
            "SELECT COUNT(*) FROM (SELECT team, MAX(week) AS w FROM data GROUP BY team) "
            "WHERE w > 'Week 7'",
            "2",
        ),
        (
            _TEAMS,
            "SELECT team FROM data GROUP BY team HAVING COALESCE(MAX(week), '') > 'Week 7'",
            "blue / red",
        ),
        (_QUARTERS, "SELECT SUM(sales) FROM data WHERE quarter >= 'Q3'", "5"),
        (_QUARTERS, "SELECT SUM(sales) FROM data WHERE quarter < 'Q2'", "2"),
        (_QUARTERS, "SELECT SUM(sales) FROM data WHERE quarter LIKE '%2024'", "6"),
        (_WITH_A_GAP, "SELECT MIN(week) FROM data", "Week 1"),
        (_WITH_A_WORD, "SELECT MIN(week) FROM data WHERE week > 'I'", "Week 1"),
        (_WITH_A_WORD, "SELECT COUNT(DISTINCT week) FROM data", "4"),
        (_WITH_A_WORD, "SELECT week FROM data WHERE week = 'Holiday' ORDER BY week", "Holiday"),
        (_WEEKS, "SELECT week FROM data ORDER BY LENGTH(week), week LIMIT 2", "Week 2 / Week 9"),
        (_WEEKS, "SELECT week FROM data WHERE week LIKE 'Week 1%'", "Week 10 / Week 11"),
        (
            _WEEKS,
            "SELECT week FROM data ORDER BY CAST(SUBSTR(week, 6) AS INTEGER) LIMIT 2",
            "Week 2 / Week 9",
        ),
        (
            _SKUS,
            "SELECT a.sku, b.sku FROM data a JOIN data b ON a.sku < b.sku",
            "A10 | A2 / A1 | A2 / A1 | A10",
        ),
    ],
)
def test_an_answer_that_is_right_anyway_gets_no_remark(table: str, sql: str, rows: str) -> None:
    assert _ask(table, sql) == (rows, "")


@pytest.mark.parametrize(
    ("table", "sql", "rows", "better", "best"),
    [
        (_WITH_A_WORD, "SELECT MAX({}) FROM data", "Week 2", "week", "Week 10"),
        (
            _WITH_A_WORD,
            "SELECT week FROM data ORDER BY {} DESC LIMIT 2",
            "Week 2 / Week 10",
            "week",
            "Week 10 / Week 2",
        ),
        (
            _TEAMS,
            "SELECT team FROM data GROUP BY team HAVING MAX({}) > 'Week 9'",
            "",
            "week",
            "blue",
        ),
        (
            _WEEKS,
            "SELECT team, w FROM (SELECT team, week || '' AS w FROM data) ORDER BY {} LIMIT 1",
            "a | Week 10",
            "w",
            "b | Week 2",
        ),
        (
            _QUARTERS,
            "SELECT SUM(sales) FROM data WHERE {} >= 'Q1 2024'",
            "7",
            "quarter",
            "6",
        ),
        (_BINS, "SELECT MIN(sku), MAX({}) FROM data", "A1 | Bin 9", "bin", "A1 | Bin 11"),
        (_BINS, "SELECT MAX({}), MIN(sku) FROM data", "Bin 9 | A1", "bin", "Bin 11 | A1"),
    ],
)
def test_the_remark_names_what_was_compared(
    table: str, sql: str, rows: str, better: str, best: str
) -> None:
    found, remark = _ask(table, sql.format(better))

    assert found == rows
    assert remark.startswith(f"{better} was compared letter by letter, so")
    assert remark.endswith(f"write COLLATE parts behind it: {better} COLLATE parts.")
    assert _ask(table, sql.format(f"{better} COLLATE parts")) == (best, "")


def test_each_of_two_columns_gets_its_own_remark() -> None:
    table = "sku,bin\nA9,Bin 9\nA10,Bin 10\n"
    rows, remark = _ask(table, "SELECT MAX(sku), MAX(bin) FROM data")

    assert rows == "A9 | Bin 9"
    assert "sku was compared letter by letter, so 'A9' is above 'A10'." in remark
    assert "bin was compared letter by letter, so 'Bin 9' is above 'Bin 10'." in remark


def test_another_spelling_is_still_found() -> None:
    with pytest.raises(QueryError, match="Use week = 'Week 10'"):
        _ask(_WEEKS, "SELECT team FROM data WHERE week = 'week 10'")


def test_the_remark_keeps_the_warning_about_mixed_columns() -> None:
    """BB-1119: only the remark about the order was left."""
    orders = "order_id,city,customer\nORD-9,Rome,Ana\nORD-10,Oslo,Bo\n"
    others = "order_id,customer,city\nORD-11,Cy,Bern\n"
    sql = 'SELECT * FROM data UNION ALL SELECT * FROM "b.csv" ORDER BY order_id'

    _, remark = _ask(orders, sql, b=others)

    assert "The files don't have the same columns in the same order" in remark
    assert "order_id was compared letter by letter, so 'ORD-9' is above 'ORD-10'." in remark
