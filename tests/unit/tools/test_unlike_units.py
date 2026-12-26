"""Differences between two columns, of which one is in grams and the other one in kilograms."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_PARTS = "part,net,gross\nA,900 g,1 kg\nB,400 g,0.5 kg\n"
_IN_KG = "part,net,gross\nA,0.9 kg,1 kg\nB,0.4 kg,0.5 kg\n"
_PLAIN = "part,net,gross\nA,900,1 kg\nB,400,0.5 kg\n"
_WITH_A_NUMBER = "part,net,gross\nA,900 g,1 kg\nB,400,0.5 kg\n"
_WITH_A_WORD = "part,net,gross\nA,900 g,1 kg\nB,400 g,0.5 kg\nC,TBD,2 kg\n"
_JOBS = "job,plan,used\na,2 h,90 min\nb,1 h,75 min\n"
_PRICES = "id,eur,usd,rate\n1,10 €,$20,0.5\n2,30 €,$5,0.5\n"
_GOODS = "kind,net,gross\ntea,900 g,1.1 kg\nrice,1200 g,1.4 kg\nspice,80 g,0.1 kg\n"
_MIXED = "id,mass,volume\n1,2 kg,3 l\n2,5 kg,1 l\n"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT part, {gross} - {net} FROM data", "A | 0.1 / B | 0.1"),
        ("SELECT SUM({gross}) - SUM({net}) FROM data", "0.2"),
        ("SELECT ROUND(SUM({gross} - {net}), 2) FROM data", "0.2"),
        ("SELECT COALESCE({gross}, 0) - COALESCE({net}, 0) FROM data", "0.1 / 0.1"),
        ("SELECT CAST({gross} AS REAL) + {net} FROM data", "1.9 / 0.9"),
        ("SELECT part FROM data WHERE {gross} > {net}", "A / B"),
        (
            "WITH t AS (SELECT part, {net} AS n, {gross} AS g FROM data) SELECT part, g - n FROM t",
            "A | 0.1 / B | 0.1",
        ),
    ],
)
def test_grams_are_not_subtracted_from_kilograms(ask: Ask, sql: str, rows: str) -> None:
    """BB-1113: 1 kg without 900 g was -899."""
    refused = ask(_PARTS, sql.format(gross="to_number(gross)", net="to_number(net)"))
    in_kg = sql.format(gross="to_number(gross, 'kg')", net="to_number(net, 'kg')")

    assert "gross is in kg and net in g, so their numbers can't be subtracted" in refused
    assert "Use to_number(gross, 'kg') and to_number(net, 'kg')." in refused
    assert ask(_PARTS, in_kg) == rows


@pytest.mark.parametrize(
    ("table", "sql", "advice"),
    [
        (_PARTS, "SELECT gross - net FROM data", "to_number(gross, 'kg') and to_number(net, 'kg')"),
        (_PARTS, "SELECT to_number(gross, 'g') - to_number(net, 'kg') FROM data", "'g')."),
        (_PARTS, "SELECT MAX(net) < MAX(gross) FROM data", "to_number(net, 'g')"),
        (_PARTS, "SELECT MAX(net) > '0.95 kg' FROM data", "950 in place of '0.95 kg'"),
        (_WITH_A_NUMBER, "SELECT to_number(gross) - to_number(net) FROM data", "to_number(net, "),
        (_WITH_A_WORD, "SELECT part FROM data WHERE net < gross", "to_number(net, 'g')"),
        (_JOBS, "SELECT to_number(plan) - to_number(used) FROM data", "to_number(used, 'h')"),
    ],
)
def test_other_ways_to_mix_two_units_are_refused(
    ask: Ask, table: str, sql: str, advice: str
) -> None:
    refused = ask(table, sql)

    assert "so their numbers can't be subtracted, added up, or compared" in refused
    assert advice in refused


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(to_number(eur)) + SUM(to_number(usd)) FROM data",
        "SELECT to_number(eur) - to_number(usd) FROM data",
        "SELECT id FROM data WHERE eur < usd",
    ],
)
def test_euros_and_dollars_of_two_columns_need_a_rate(ask: Ask, sql: str) -> None:
    refused = ask(_PRICES, sql)

    assert "eur is in € and usd in $, which can't be subtracted, added up, or compared" in refused
    assert "multiply one of them by a rate first" in refused


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_IN_KG, "SELECT ROUND(to_number(gross) - to_number(net), 2) FROM data", "0.1 / 0.1"),
        (_IN_KG, "SELECT part FROM data WHERE net < gross", "A / B"),
        (_PLAIN, "SELECT to_number(gross) * 1000 - net FROM data", "100 / 100"),
        (_PLAIN, "SELECT to_number(gross) - net FROM data", "-899 / -399.5"),
        (_PARTS, "SELECT to_number(gross) * 1000 - to_number(net) FROM data", "100 / 100"),
        (_PARTS, "SELECT to_number(net) - to_number(gross) * 1000 FROM data", "-100 / -100"),
        (_PARTS, "SELECT to_number(gross) - to_number(net) / 1000 FROM data", "0.1 / 0.1"),
        (_PARTS, "SELECT SUM(to_number(gross)) - SUM(to_number(net) / 1000) FROM data", "0.2"),
        (_PARTS, "SELECT to_number(gross), to_number(net) FROM data", "1 | 900 / 0.5 | 400"),
        (
            _PARTS,
            "SELECT part FROM data WHERE to_number(net) > 500 AND to_number(gross) > 0.4",
            "A",
        ),
        (
            _PARTS,
            "WITH t AS (SELECT to_number(d.net) / 1000 AS n, to_number(d.gross) AS g FROM data d) "
            "SELECT g - n FROM t",
            "0.1 / 0.1",
        ),
        (_JOBS, "SELECT to_number(plan) * 60 - to_number(used) FROM data", "30 / -15"),
        (_PRICES, "SELECT SUM(to_number(eur)), SUM(to_number(usd)) FROM data", "40 | 25"),
        (_PRICES, "SELECT to_number(eur) + to_number(usd) * rate FROM data", "20 / 32.5"),
        (
            _PRICES,
            "SELECT id FROM data WHERE to_number(eur) > 5 AND to_number(usd) > 5",
            "1",
        ),
        (_MIXED, "SELECT id FROM data WHERE to_number(mass) > to_number(volume)", "2"),
    ],
)
def test_other_calculations_with_two_columns_are_answered(
    ask: Ask, table: str, sql: str, rows: str
) -> None:
    assert ask(table, sql) == rows


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_PARTS, "SELECT part FROM data WHERE net < gross", "A / B"),
        (_PARTS, "SELECT COUNT(*) FROM data WHERE net >= gross", "0"),
        (_JOBS, "SELECT job FROM data WHERE used > plan", "b"),
        (_PARTS, "SELECT part FROM data WHERE net > '0.5 kg'", "A"),
        (_PARTS, "SELECT part FROM data WHERE net BETWEEN '0.3 kg' AND '0.5 kg'", "B"),
        (_PARTS, "SELECT part FROM data WHERE net IN ('0.9 kg')", "A"),
        (_PARTS, "SELECT CASE WHEN net > '0.5 kg' THEN 'more' ELSE '' END FROM data", "more / "),
    ],
)
def test_amounts_in_two_units_can_be_compared(ask: Ask, table: str, sql: str, rows: str) -> None:
    """BB-1115: the answer was right, but it was refused, and the advice led to a wrong one."""
    assert ask(table, sql) == rows


@pytest.mark.parametrize(
    "condition",
    [
        "net < gross GROUP BY kind HAVING MAX(net) > '100 g'",
        "net < gross AND TRIM(net) > '100 g'",
        "net < gross AND kind IN (SELECT kind FROM data WHERE COALESCE(net, '') > '100 g')",
    ],
)
def test_a_right_comparison_hides_no_wrong_one(ask: Ask, condition: str) -> None:
    """BB-1127: beside net < gross, no other comparison of these columns was checked."""
    sql = f"SELECT kind FROM data WHERE {condition}"

    assert "SQLite compares amounts letter by letter behind a function" in ask(_GOODS, sql)


@pytest.mark.parametrize(
    "condition",
    [
        "net < gross GROUP BY kind HAVING MAX(to_number(net)) > 100",
        "net < gross AND to_number(net) > 100 ORDER BY kind",
        "net > '0.1 kg' AND to_number(gross) < 5 ORDER BY kind",
    ],
)
def test_numbers_beside_a_right_comparison_are_answered(ask: Ask, condition: str) -> None:
    assert ask(_GOODS, f"SELECT kind FROM data WHERE {condition}") == "rice / tea"
