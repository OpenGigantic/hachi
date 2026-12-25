"""Questions that SQLite answers in another way than people mean them."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_GAMES = "team,won,played\nA,3,4\nB,2,4\nC,1,4\nD,4,4\n"
_PACKS = "item,price,pack\nA,100.00,3\nB,59.90,4\n"
_TIMES = "day,time\n1,2:21\n2,5:37\n3,0:33\n"
_PAID = "id,paid,amount\n1,2026-01-03 09:00,5\n2,2026-01-31 14:30,7\n3,2026-02-02 10:00,9\n"
_PAID_IN_GERMANY = _PAID.replace("2026-01-03", "03.01.2026").replace("2026-01-31", "31.01.2026")
_BILLS = "id,due,amount\n1,2026-01-03,5\n2,2026-01-31,7\n3,2026-02-02,9\n"
_MINUTES = (
    "CAST(split_part(time, ':', 1) AS INTEGER) * 60 + CAST(split_part(time, ':', 2) AS INTEGER)"
)


@pytest.mark.parametrize(
    ("table", "sql"),
    [
        (_GAMES, "SELECT team, won / played * 100.0 FROM data"),
        (_GAMES, "SELECT SUM(won) / SUM(played), AVG(won) FROM data"),
        (_GAMES, "SELECT team FROM data WHERE won / played >= 0.5"),
        (_GAMES, "SELECT team FROM data ORDER BY played / won LIMIT 1"),
        (_PACKS, "SELECT item, price / pack * 1.19 FROM data"),
        (_TIMES, f"SELECT SUM({_MINUTES}) / 60 AS hours, SUM({_MINUTES}) FROM data"),
    ],
)
def test_a_division_keeps_its_rest(ask: Ask, table: str, sql: str) -> None:
    """BB-944: the remark about it went away as soon as there was a 1.19 in the question."""
    refused = ask(table, sql)

    assert "A division of two whole numbers drops the rest" in refused
    assert refused.startswith("Error: ")


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_GAMES, "SELECT SUM(won) * 1.0 / SUM(played), AVG(won) FROM data", "0.625 | 2.5"),
        (_GAMES, "SELECT CAST(SUM(played) / SUM(won) AS INTEGER) FROM data", "1"),
        (_GAMES, "SELECT SUM(played) / 4 FROM data", "4"),
        (_GAMES, "SELECT (75 / 60) || ' h ' || (75 % 60) FROM data LIMIT 1", "1 h 15"),
        (_GAMES, "SELECT 1987 / 10 * 10 FROM data LIMIT 1", "1980"),
        (_GAMES, "SELECT (1987 / 10) * 10 FROM data LIMIT 1", "1980"),
        (_PACKS, "SELECT ROUND(SUM(price / pack), 1) FROM data WHERE item = 'B'", "15"),
    ],
)
def test_other_divisions_are_answered(ask: Ask, table: str, sql: str, rows: str) -> None:
    assert ask(table, sql) == rows


@pytest.mark.parametrize(
    "condition",
    [
        "paid BETWEEN '2026-01-01' AND '2026-01-31'",
        "paid >= '2026-01-01' AND paid <= '2026-01-31'",
        "'2026-01-31' >= paid",
        "to_date(paid) <= '2026-01-31'",
    ],
)
def test_the_last_day_is_a_whole_day(ask: Ask, condition: str) -> None:
    """BB-945: a payment in the afternoon of the last day was missing in the sum of the month."""
    table = _PAID_IN_GERMANY if "to_date" in condition else _PAID
    refused = ask(table, f"SELECT SUM(amount) FROM data WHERE {condition}")

    assert "a time such as '2026-01-31 14:30' is after it" in refused
    assert "date(to_date(paid)) <= '2026-01-31'" in refused


def test_the_advice_puts_a_name_with_a_space_in_quotes(ask: Ask) -> None:
    table = _PAID.replace("paid", "paid at")
    refused = ask(table, "SELECT SUM(amount) FROM data WHERE \"paid at\" <= '2026-01-31'")
    advice = "date(to_date(\"paid at\")) <= '2026-01-31'"

    assert advice in refused
    assert ask(table, f"SELECT SUM(amount) FROM data WHERE {advice}") == "12"


def test_after_a_day_is_after_its_end(ask: Ask) -> None:
    refused = ask(_PAID, "SELECT COUNT(*) FROM data WHERE paid > '2026-01-31'")

    assert "a time such as '2026-01-31 14:30' is after it" in refused


@pytest.mark.parametrize(
    ("table", "condition", "rows"),
    [
        (_PAID, "date(to_date(paid)) <= '2026-01-31'", "12"),
        (_PAID_IN_GERMANY, "date(to_date(paid)) <= '2026-01-31'", "12"),
        (_PAID, "date(to_date(paid)) > '2026-01-31'", "9"),
        (_PAID, "paid <= '2026-01-31 00:00'", "5"),
        (_PAID, "paid < '2026-02-01'", "12"),
        (_PAID, "paid >= '2026-01-31'", "16"),
        (_PAID, "paid <= '2026-01-30'", "5"),
        (_PAID, "paid BETWEEN '2026-01-31' AND '2026-02-28'", "16"),
        (_BILLS, "due BETWEEN '2026-01-01' AND '2026-01-31'", "12"),
        (_BILLS, "due > '2026-01-31'", "9"),
    ],
)
def test_other_periods_are_answered(ask: Ask, table: str, condition: str, rows: str) -> None:
    assert ask(table, f"SELECT SUM(amount) FROM data WHERE {condition}") == rows
