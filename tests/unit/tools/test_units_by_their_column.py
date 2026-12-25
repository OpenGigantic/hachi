"""Units and short forms that only the other cells of a column explain."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    Ask = Callable[..., str]


def _table(cells: Sequence[str]) -> str:
    return "id,x\n" + "".join(f'{number},"{cell}"\n' for number, cell in enumerate(cells, 1))


@pytest.mark.parametrize(
    ("cells", "total", "most"),
    [
        (("58,000 km", "112000", "39k", "95,500 km"), "304500", "2"),
        (("850K", "1.2M", "45K", "3.4M"), "5495000", "4"),
        (("$1.2M", "$850,000", "$2M"), "4050000", "3"),
        (("Rp 150.000", "195rb", "1,2 jt", "IDR 1.480.000"), "3025000", "4"),
        (("3 Mio. €", "450 T€", "1,5 Mio. €"), "4950000", "1"),
        (("₹ 3.5 lakh", "₹ 1.2 crore", "₹ 90,000"), "12440000", "2"),
        (("5.4 mmol/L", "7.9 mmol/L", "pending", "12.1 mmol/L"), "25.4", "4"),
        (("98 mg/dL", "104", "unknown", "121 mg/dL"), "323", "4"),
        (("€ 45/h", "€ 120/h", "€ 9.50/h"), "174.5", "2"),
        (("512 p.", "96 p.", "1448 p."), "2056", "3"),
        (("60 mnt", "45 mnt", "120 mnt"), "225", "3"),
    ],
)
def test_short_forms_and_rates_are_read(
    ask: Ask, cells: Sequence[str], total: str, most: str
) -> None:
    """BB-940: the car with 39k was the one with the most kilometers."""
    table = _table(cells)

    assert ask(table, "SELECT SUM(to_number(x)) FROM data").split(" / ")[0] == total
    order = "SELECT id FROM data ORDER BY to_number(x) DESC LIMIT 1"
    assert ask(table, order).split(" / ")[0] == most


@pytest.mark.parametrize(
    "cells",
    [
        ("5 K", "300 K", "20 K"),
        ("38M", "40L", "9M"),
        ("1,250k", "2,100k", "300,125k"),
        ("12 A/C", "3 B/D", "9 A/C"),
    ],
)
def test_other_letters_stand_for_no_zeros(ask: Ask, cells: Sequence[str]) -> None:
    answer = ask(_table(cells), "SELECT MAX(to_number(x)) FROM data")

    assert "000" not in answer.split(" / ")[0]


@pytest.mark.parametrize(
    ("cells", "unit", "total", "most"),
    [
        (("30 min", "45m", "1 hr", "tbc", "15 min"), "min", "150", "3"),
        (("12 months", "1 yr", "6 mo", "24m"), "months", "54", "4"),
        (("5 km", "800 m", "12 km"), "m", "17800", "3"),
    ],
)
def test_an_m_is_a_minute_or_a_month_beside_others(
    ask: Ask, cells: Sequence[str], unit: str, total: str, most: str
) -> None:
    """BB-941: beside "30 min", 45m was a length, so the column was compared by letters."""
    table = _table(cells)

    summed = ask(table, f"SELECT SUM(to_number(x, '{unit}')) FROM data")
    assert summed.split(" / ")[0] == total
    order = f"SELECT id FROM data ORDER BY to_number(x, '{unit}') DESC LIMIT 1"
    assert ask(table, order).split(" / ")[0] == most


@pytest.mark.parametrize("sql", ["SELECT MAX(x) FROM data", "SELECT AVG(x) FROM data"])
def test_a_break_of_45m_is_not_overlooked(ask: Ask, sql: str) -> None:
    table = _table(("30 min", "45m", "30 min", "1 hr", "tbc"))

    assert "to_number(x, 'min')" in ask(table, sql)


def test_an_m_stays_a_meter_where_another_column_has_meters(ask: Ask) -> None:
    table = "id;rest;length\n1;30 min;400 m\n2;45m;1 km\n3;1 h;90 m\n"

    assert ask(table, "SELECT SUM(to_number(length, 'm')) FROM data") == "1490"
    assert ask(table, "SELECT id FROM data ORDER BY length DESC LIMIT 1") == "2"


def test_stray_units_among_numbers_are_only_remarks(ask: Ask) -> None:
    """In a Czech list of books, "96 s." and "150 str." both mean pages."""
    table = _table(("312", "184", "96 s.", "240", "1028", "412", "76", "150 str.", "98"))

    assert ask(table, "SELECT id FROM data ORDER BY x DESC LIMIT 1") == "5"
    assert ask(table, "SELECT COUNT(*) FROM data WHERE x > 100") == "6"
    assert ask(table, "SELECT SUM(to_number(x)) FROM data") == "2596"


_ROWS = ("9 sofás", "12 sofás", "1 sofá", "130 sofás", "por definir")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM data ORDER BY x DESC LIMIT 1",
        "SELECT COUNT(*) FROM data WHERE x > 10",
        "SELECT MAX(x) FROM data",
    ],
)
def test_a_column_has_a_unit_that_nobody_listed(ask: Ask, sql: str) -> None:
    """BB-942: 9 of an unknown unit were more than 130."""
    assert "Use to_number(x), which is 9 for '9 sofás'" in ask(_table(_ROWS), sql)


@pytest.mark.parametrize(
    ("cells", "sql", "rows"),
    [
        (_ROWS, "SELECT id FROM data ORDER BY to_number(x) DESC LIMIT 1", "4"),
        (_ROWS, "SELECT COUNT(*) FROM data WHERE to_number(x) > 10", "2"),
        (_ROWS, "SELECT id FROM data WHERE x = '9 sofás'", "1"),
        (_ROWS, "SELECT COUNT(DISTINCT x) FROM data", "5"),
        (("7 Samurai", "12 Monkeys", "9 Songs"), "SELECT MAX(x) FROM data", "9 Songs"),
        (("7 Oak Ave", "12 Oak Ave", "9 Oak Ave"), "SELECT MAX(x) FROM data", "9 Oak Ave"),
        (("7 B", "12 B", "9 B"), "SELECT MAX(x) FROM data", "9 B"),
        (("9 am", "10 am", "5 pm"), "SELECT MAX(x) FROM data", "9 am"),
    ],
)
def test_a_unit_is_the_only_word_behind_the_numbers(
    ask: Ask, cells: Sequence[str], sql: str, rows: str
) -> None:
    assert ask(_table(cells), sql).split(" / ")[0] == rows
