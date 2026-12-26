"""BB-1117: Week 10 came before Week 2, Q4 2023 after Q2 2024, and 9/20 was the best score."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from hachi.tools._table_questions import Source
from hachi.tools._table_questions import ask as ask_with_remarks

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_WEEKS = "team,week\na,Week 9\na,Week 10\nb,Week 2\nb,Week 11\n"
_QUARTERS = "quarter\nQ4 2023\nQ1 2024\nQ2 2024\n"
_WITH_A_WORD = "week\nWeek 1\nWeek 2\nWeek 10\nHoliday\n"


def _write(cells: tuple[str, ...]) -> str:
    return "\n".join(["name", *(f'"{cell}"' for cell in cells)]) + "\n"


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
        ("2023 Q4", "2024 Q1"),
        ("H2 2023", "H1 2024"),
        ("KW 52/2023", "KW 9/2024", "KW 10/2024"),
        ("2023-W52", "2024-W9", "2024-W10"),
    ],
)
def test_texts_with_one_number_are_sorted_by_it(ask: Ask, cells: tuple[str, ...]) -> None:
    table = _write(cells[::-1])

    assert ask(table, "SELECT name FROM data ORDER BY name") == " / ".join(cells)
    assert ask(table, "SELECT MIN(name), MAX(name) FROM data") == f"{cells[0]} | {cells[-1]}"
    assert ask(table, "SELECT name FROM data ORDER BY name DESC LIMIT 1") == cells[-1]
    assert ask(table, f"SELECT COUNT(*) FROM data WHERE name > '{cells[0]}'") == str(len(cells) - 1)
    assert ask(table, f"SELECT name FROM data WHERE name = '{cells[-1]}'") == cells[-1]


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
    ],
)
def test_other_texts_with_numbers_keep_the_order_of_letters(
    ask: Ask, cells: tuple[str, ...]
) -> None:
    table = _write(cells[::-1])
    sql = "SELECT name FROM data ORDER BY name"

    assert ask(table, sql) == " / ".join(cells)
    assert "COLLATE parts" not in ask_with_remarks(Source(table, "csv"), sql)


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_QUARTERS, "SELECT quarter FROM data WHERE quarter >= 'Q1 2024'", "Q1 2024 / Q2 2024"),
        (_QUARTERS, "SELECT quarter FROM data ORDER BY SUBSTR(quarter, 4), quarter LIMIT 1", None),
        (_WEEKS, "SELECT week FROM data ORDER BY LENGTH(week), week LIMIT 2", "Week 2 / Week 9"),
        (
            _WEEKS,
            "SELECT week FROM data ORDER BY CAST(SUBSTR(week, 6) AS INTEGER) LIMIT 2",
            "Week 2 / Week 9",
        ),
        (_WEEKS, "SELECT week FROM data ORDER BY week COLLATE BINARY LIMIT 1", "Week 10"),
        (_WEEKS, "SELECT week FROM data WHERE week LIKE 'Week 1%'", "Week 10 / Week 11"),
        (_WEEKS, "SELECT team, MAX(week) FROM data GROUP BY team", "a | Week 10 / b | Week 11"),
    ],
)
def test_other_ways_to_ask_are_still_right(
    ask: Ask, table: str, sql: str, rows: str | None
) -> None:
    assert ask(table, sql) == (rows or "Q4 2023")


def test_a_number_behind_a_function_is_not_lost(ask: Ask) -> None:
    sql = "SELECT team, w FROM (SELECT team, week || '' AS w FROM data) ORDER BY {} LIMIT 1"

    assert "Write COLLATE parts behind it: w COLLATE parts" in ask(_WEEKS, sql.format("w"))
    assert ask(_WEEKS, sql.format("w COLLATE parts")) == "b | Week 2"


def test_the_last_week_of_each_team_is_sorted_by_its_number(ask: Ask) -> None:
    table = "team,week\na,Week 9\na,Week 8\nb,Week 10\nb,Week 2\n"
    sql = "SELECT team, MAX(week) AS w FROM data GROUP BY team ORDER BY {} DESC"

    assert "Write COLLATE parts behind it: w COLLATE parts" in ask(table, sql.format("w"))
    assert ask(table, sql.format("w COLLATE parts")) == "b | Week 10 / a | Week 9"


def test_another_spelling_is_still_found(ask: Ask) -> None:
    refused = ask(_WEEKS, "SELECT team FROM data WHERE week = 'week 10'")

    assert "Use week = 'Week 10'" in refused


def test_the_order_is_told_beside_the_name() -> None:
    weeks = ask_with_remarks(Source(_WEEKS, "csv"), "SELECT 1")
    quarters = ask_with_remarks(Source(_QUARTERS, "csv"), "SELECT 1")

    assert "week (texts such as 'Week 9', sorted by the number)" in weeks
    assert "quarter (texts such as 'Q4 2023', sorted by the year)" in quarters


@pytest.mark.parametrize(
    ("sql", "rows", "better", "best"),
    [
        (
            "SELECT week FROM data ORDER BY {}",
            ["Holiday", "Week 1", "Week 10", "Week 2"],
            "week COLLATE parts",
            ["Holiday", "Week 1", "Week 2", "Week 10"],
        ),
        ("SELECT MAX({}) FROM data", ["Week 2"], "week COLLATE parts", ["Week 10"]),
    ],
)
def test_beside_words_the_order_stays_and_gets_a_remark(
    sql: str, rows: list[str], better: str, best: list[str]
) -> None:
    def _ask(question: str) -> tuple[list[str], str]:
        answer = ask_with_remarks(Source(_WITH_A_WORD, "csv"), question)
        *found, remark = answer.split("\n\n", 1)[1].splitlines()[1:]
        return found, remark

    found, remark = _ask(sql.format("week"))

    assert found == rows
    assert "week was compared letter by letter, so 'Week 2' is above 'Week 10'" in remark
    assert f"write COLLATE parts behind it: {better}." in remark
    assert _ask(sql.format(better)) == (best, f"({len(best)} row{'s' if len(best) > 1 else ''})")


@pytest.mark.parametrize(
    ("cells", "highest"),
    [
        (("A1", "A10", "A2"), "A10"),
        (("10a", "9a"), "10a"),
        (("Task #12", "Task #3"), "Task #12"),
        (("Room 12", "Room 3"), "Room 12"),
        (("DIN 10", "DIN 7"), "DIN 10"),
        (("12 Oak Ave", "7 Oak Ave"), "12 Oak Ave"),
    ],
)
def test_names_with_a_number_stay_texts_and_get_a_remark(
    ask: Ask, cells: tuple[str, ...], highest: str
) -> None:
    table, sql = _write(cells[::-1]), "SELECT MAX(name) FROM data"
    answer = ask_with_remarks(Source(table, "csv"), sql)

    assert ask(table, "SELECT name FROM data ORDER BY name") == " / ".join(cells)
    assert ask(table, sql) == cells[-1]
    assert "write COLLATE parts behind it: name COLLATE parts." in answer
    assert ask(table, "SELECT MAX(name COLLATE parts) FROM data") == highest


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT MIN(week) FROM data",
        "SELECT week FROM data",
        "SELECT COUNT(DISTINCT week) FROM data",
        "SELECT week FROM data WHERE week = 'Holiday' ORDER BY week",
    ],
)
def test_beside_words_no_remark_is_needed_if_nothing_changes(sql: str) -> None:
    assert "COLLATE parts" not in ask_with_remarks(Source(_WITH_A_WORD, "csv"), sql)
