"""BB-879: questions in which SQLite forgets that a column goes by its numbers."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_PRICES = (
    'name,cat,price\na,x,"1,200.00"\nb,x,950.00\nc,y,"12,500.00"\nd,y,80.00\ne,z,9.00\n'  # 14739
)
_MOST = "SELECT cat, MAX(price) AS m FROM data GROUP BY cat"
_NUMBERS = _MOST.replace("price", "to_number(price)")
_AVERAGE = "SELECT AVG(to_number(price)) AS a FROM data"


@pytest.mark.parametrize(
    ("sql", "corrected", "right"),
    [
        (
            "SELECT cat FROM data GROUP BY cat HAVING MAX(price) > MIN(price)",
            "SELECT cat FROM data GROUP BY cat "
            "HAVING MAX(to_number(price)) > MIN(to_number(price))",
            "x / y",
        ),
        (
            f"SELECT name FROM data d JOIN ({_AVERAGE}) s WHERE s.a < d.price",
            f"SELECT name FROM data d JOIN ({_AVERAGE}) s WHERE s.a < to_number(d.price)",
            "c",
        ),
        (
            f"WITH t AS ({_MOST}) SELECT cat FROM t WHERE 1000 < m",
            f"WITH t AS ({_NUMBERS}) SELECT cat FROM t WHERE 1000 < m",
            "x / y",
        ),
        (
            f"WITH t AS ({_MOST}) SELECT cat FROM t WHERE m > 500 + 500",
            f"WITH t AS ({_NUMBERS}) SELECT cat FROM t WHERE m > 500 + 500",
            "x / y",
        ),
        (
            f"SELECT cat FROM ({_MOST}) ORDER BY m DESC",
            f"SELECT cat FROM ({_NUMBERS}) ORDER BY m DESC",
            "y / x / z",
        ),
        (
            f"SELECT * FROM ({_MOST}) ORDER BY 2 DESC",
            f"SELECT * FROM ({_NUMBERS}) ORDER BY 2 DESC",
            "y | 12500 / x | 1200 / z | 9",
        ),
        (
            "SELECT name FROM data ORDER BY MAX(price, 1000) DESC, name LIMIT 3",
            "SELECT name FROM data ORDER BY MAX(to_number(price), 1000) DESC, name LIMIT 3",
            "c / a / b",
        ),
        (
            "SELECT SUM(CEIL(price)) FROM data",
            "SELECT SUM(CEIL(to_number(price))) FROM data",
            "14739",
        ),
        (
            "WITH t(c, m) AS (SELECT cat, price FROM data) SELECT SUM(m) FROM t",
            "WITH t(c, m) AS (SELECT cat, to_number(price) FROM data) SELECT SUM(m) FROM t",
            "14739",
        ),
    ],
)
def test_an_order_that_got_lost_is_noticed(ask: Ask, sql: str, corrected: str, right: str) -> None:
    refused = ask(_PRICES, sql)

    assert refused == right or "to_number(price)" in refused
    assert refused == right or refused.startswith("Error")
    assert ask(_PRICES, corrected) == right


def test_an_unusual_name_hides_no_amount(ask: Ask) -> None:
    """The euro sign ended the name, so the sum counted 1,200 as 1."""
    table = 'item,Preis_\u20ac\na,"1,200"\nb,950\n'

    assert "Use to_number(" in ask(table, "SELECT SUM(Preis_\u20ac) FROM data")
    assert ask(table, 'SELECT SUM(to_number("Preis_\u20ac")) FROM data') == "2150"


@pytest.mark.parametrize(
    ("sql", "right"),
    [
        ("SELECT name FROM data ORDER BY price DESC LIMIT 2", "c / a"),
        ("SELECT name FROM data WHERE price >= 1200", "a / c"),
        ("SELECT name FROM data WHERE price = '1,200.00'", "a"),
        ("SELECT name FROM data WHERE price IN ('1,200.00', 9)", "a / e"),
        ("SELECT cat, COUNT(*) FROM data WHERE price < 1000 GROUP BY cat", "x | 1 / y | 1 / z | 1"),
        ("SELECT to_number(price) / 7 FROM data WHERE name = 'd'", "11.4285714285714"),
        ("SELECT name FROM data WHERE price LIKE '%.00' AND price > 1000", "a / c"),
        ("SELECT SUM(CAST(REPLACE(price, ',', '') AS REAL)) FROM data", "14739"),
        ("SELECT name FROM data WHERE LENGTH(price) > 6 ORDER BY price", "a / c"),
        ("SELECT GROUP_CONCAT(price, '; ') FROM data WHERE cat = 'x'", "1,200.00; 950.00"),
    ],
)
def test_what_keeps_the_order_is_still_answered(ask: Ask, sql: str, right: str) -> None:
    assert ask(_PRICES, sql) == right


@pytest.mark.parametrize(
    ("sql", "corrected", "right"),
    [
        (
            'SELECT name, price FROM data EXCEPT SELECT name, price FROM "other.csv"',
            "SELECT name, to_number(price) FROM data EXCEPT "
            'SELECT name, to_number(price) FROM "other.csv"',
            "c | 5",
        ),
        (
            'SELECT COUNT(*) FROM data NATURAL JOIN "other.csv"',
            'SELECT COUNT(*) FROM data a JOIN "other.csv" b ON a.name = b.name '
            "AND to_number(a.price) = to_number(b.price)",
            "2",
        ),
        (
            'SELECT COUNT(*) FROM data JOIN "other.csv" USING (name, price)',
            'SELECT COUNT(*) FROM data a JOIN "other.csv" b ON a.name = b.name '
            "AND to_number(a.price) = to_number(b.price)",
            "2",
        ),
        (
            "SELECT name FROM data WHERE (name, price) NOT IN "
            '(SELECT name, price FROM "other.csv")',
            "SELECT name FROM data WHERE (name, to_number(price)) NOT IN "
            '(SELECT name, to_number(price) FROM "other.csv")',
            "c",
        ),
    ],
)
def test_numbers_are_the_same_as_amounts_in_another_file(
    ask: Ask, sql: str, corrected: str, right: str
) -> None:
    numbers, amounts = "name,price\na,1200\nb,950\nc,5\n", 'name,price\na,"$1,200"\nb,$950\n'

    refused = ask(numbers, sql, other=amounts)

    assert refused.startswith("Error")
    assert "to_number(price)" in refused
    assert ask(numbers, corrected, other=amounts) == right
