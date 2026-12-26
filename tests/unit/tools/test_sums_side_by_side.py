"""BB-1022: two sums over one column, one in grams and one in kilograms, stood side by side."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_GOODS = "Kind,Weight,Note\nA,500 g,x\nA,250 g,y\nB,2 kg,x\nB,5 kg,y\n"
_PRICES = (
    "Shop,Currency,Price\nBerlin,EUR,\u20ac5\nBerlin,EUR,\u20ac7\nBoston,USD,$4\nBoston,USD,$6\n"
)
_READ = "to_number(Weight)"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (
            f"SELECT SUM(CASE WHEN Kind = 'A' THEN {_READ} END) AS a, "
            f"SUM(CASE WHEN Kind = 'B' THEN {_READ} END) AS b FROM data",
            "750 | 7000",
        ),
        (
            f"SELECT SUM({_READ}) FILTER (WHERE Kind = 'A') AS a, "
            f"SUM({_READ}) FILTER (WHERE Kind = 'B') AS b FROM data",
            "750 | 7000",
        ),
        (
            f"SELECT (SELECT SUM({_READ}) FROM data WHERE Kind = 'B') - "
            f"(SELECT SUM({_READ}) FROM data WHERE Kind = 'A') AS difference",
            "6250",
        ),
        (
            f"SELECT 'A', SUM({_READ}) FROM data WHERE Kind = 'A' "
            f"UNION ALL SELECT 'B', SUM({_READ}) FROM data WHERE Kind = 'B'",
            "A | 750 / B | 7000",
        ),
        (
            f"SELECT x.s, y.s FROM (SELECT AVG({_READ}) AS s FROM data WHERE Kind = 'A') x, "
            f"(SELECT AVG({_READ}) AS s FROM data WHERE Kind = 'B') y",
            "375 | 3500",
        ),
        (
            f"SELECT SUM(CASE WHEN Note = 'x' THEN {_READ} END), "
            f"SUM(CASE WHEN Note = 'y' THEN {_READ} END) FROM data WHERE Kind = 'B'",
            "2000 | 5000",
        ),
    ],
)
def test_two_sums_in_their_own_units_are_converted(ask: Ask, sql: str, rows: str) -> None:
    assert "Use to_number(Weight, 'g'), which converts all of them" in ask(_GOODS, sql)
    assert ask(_GOODS, sql.replace(_READ, "to_number(Weight, 'g')")) == rows


@pytest.mark.parametrize(
    "inner",
    [
        "WITH c AS (SELECT Kind, Weight AS w FROM data) SELECT Kind, SUM({}) FROM c GROUP BY Kind",
        "SELECT Kind, SUM({}) FROM (SELECT Kind, d.Weight w FROM data d) GROUP BY Kind",
        "WITH b AS (SELECT Kind, Weight AS v FROM data), c AS (SELECT Kind, v AS w FROM b) "
        "SELECT Kind, SUM({}) FROM c GROUP BY Kind",
    ],
)
def test_a_column_that_is_only_passed_on_shows_no_unit(ask: Ask, inner: str) -> None:
    assert "has amounts in g and kg" in ask(_GOODS, inner.format("to_number(w)"))
    assert ask(_GOODS, inner.format("to_number(w, 'g')")) == "A | 750 / B | 7000"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (
            f"SELECT SUM({_READ}) FILTER (WHERE unit_of(Weight) = 'kg') AS kg, "
            f"SUM({_READ}) FILTER (WHERE unit_of(Weight) = 'g') AS g FROM data",
            "7 | 750",
        ),
        (
            "WITH c AS (SELECT Weight AS w, unit_of(Weight) AS u FROM data) "
            "SELECT u, SUM(to_number(w)) FROM c GROUP BY u",
            "g | 750 / kg | 7",
        ),
    ],
)
def test_sums_that_are_right_side_by_side_are_answered(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_GOODS, sql) == rows


def test_currencies_side_by_side_are_answered(ask: Ask) -> None:
    """Nothing converts them, and the question names them."""
    sql = (
        "SELECT SUM(CASE WHEN Currency = 'EUR' THEN to_number(Price) END) AS eur, "
        "SUM(CASE WHEN Currency = 'USD' THEN to_number(Price) END) AS usd FROM data"
    )

    assert ask(_PRICES, sql) == "12 | 10"


@pytest.mark.parametrize("function", ["SUM", "AVG", "TOTAL", "MAX"])
@pytest.mark.parametrize("word", ["DISTINCT", "distinct", "ALL"])
def test_different_amounts_in_two_currencies_are_not_added_up(
    ask: Ask, function: str, word: str
) -> None:
    """BB-1114: with DISTINCT or ALL in the sum, euros and dollars were added up."""
    each = f"{function}({word} to_number(Price))"
    rows = {"SUM": "10 | 12", "AVG": "5 | 6", "TOTAL": "10 | 12", "MAX": "6 | 7"}[function]
    dollars, euros = rows.split(" | ")

    assert "Price has amounts in $ and \u20ac" in ask(_PRICES, f"SELECT {each} FROM data")
    assert (
        ask(_PRICES, f"SELECT Currency, {each} FROM data GROUP BY Currency ORDER BY Currency")
        == f"EUR | {euros} / USD | {dollars}"
    )


def test_each_different_amount_counts_once(ask: Ask) -> None:
    prices = "Shop,Price\nBerlin,\u20ac5\nBerlin,\u20ac5\nBonn,\u20ac7\nBoston,$4\nBoston,$4\n"
    sql = "SELECT SUM(DISTINCT to_number(Price)) FROM data WHERE unit_of(Price) = {}"

    assert ask(prices, sql.format("'\u20ac'")) == "12"
    assert ask(prices, sql.format("'$'")) == "4"
