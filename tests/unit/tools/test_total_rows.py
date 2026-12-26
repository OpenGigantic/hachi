"""BB-961: a row with the total was added up with the rows that it already contains."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SALES = "region,product,sales\nNorth,A,100\nSouth,B,250\nEast,C,50\nTotal,,400\n"
_PARTS = (
    "Region;Monat;Umsatz\nNord;Jan;1.000,50 €\nNord;Feb;2.000,00 €\nNord gesamt;;3.000,50 €\n"
    "Süd;Jan;500,00 €\nSüd;Feb;700,25 €\nSüd gesamt;;1.200,25 €\nGesamtsumme;;4.200,75 €\n"
)
_NO_LABEL = "item,qty,price\npen,3,1.50\ncup,2,4.00\n,5,5.50\n"
_MEAN = "name,score\nAnn,80\nBo,95\nCy,85\nAverage,86.67\n"
_REPEATS = "the rows above, so"


@pytest.mark.parametrize(
    ("table", "sql", "condition", "rows"),
    [
        (_SALES, "SELECT SUM(sales) FROM data", "region IS NOT 'Total'", "400"),
        (_SALES, "SELECT COUNT(*) FROM data", "region IS NOT 'Total'", "3"),
        (_SALES, "SELECT region, MAX(sales) FROM data", "region IS NOT 'Total'", "South | 250"),
        (_NO_LABEL, "SELECT SUM(price) FROM data", "item IS NOT NULL", "5.5"),
        (_MEAN, "SELECT MIN(score), COUNT(*) FROM data", "name IS NOT 'Average'", "80 | 3"),
        (
            _PARTS,
            "SELECT SUM(to_number(Umsatz)) FROM data",
            "COALESCE(Region, '') NOT IN ('Nord gesamt', 'Süd gesamt', 'Gesamtsumme')",
            "4200.75",
        ),
        (
            "Nr,Amount\n1,10\n2,20\n3,30\nTotal,60\n",
            "SELECT AVG(Amount) FROM data",
            "Nr IS NOT 'Total'",
            "20",
        ),
    ],
)
def test_a_total_is_not_counted_again(
    ask: Ask, table: str, sql: str, condition: str, rows: str
) -> None:
    """The sum of the sales was 800. The condition that is named gives the right answer."""
    refused = ask(table, sql)

    assert _REPEATS in refused
    assert f"WHERE {condition}." in refused
    assert ask(table, f"{sql} WHERE {condition}") == rows


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT sales FROM data WHERE region = 'Total'", "400"),
        ("SELECT sales FROM data WHERE region LIKE 'total%'", "400"),
        ("SELECT region, sales FROM data WHERE sales > 200", "South | 250 / Total | 400"),
        ("SELECT product FROM data WHERE region = 'South'", "B"),
        ("SELECT SUM(sales) FROM data WHERE product IS NOT NULL", "400"),
        (
            "SELECT region, SUM(sales) FROM data GROUP BY region",
            "East | 50 / North | 100 / South | 250 / Total | 400",
        ),
    ],
)
def test_an_answer_that_shows_the_total_stays(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_SALES, sql) == rows


@pytest.mark.parametrize(
    ("table", "total"),
    [
        ("shop,liters\nShell,40\nTotal,35\nBP,50\n", "125"),  # A chain of filling stations.
        ("place,n\na,1\nb,2\nc,3\n", "6"),
        ("n,note\n1,\n2,x\n3,\n", "6"),
        ("item,n\npen,5\ncup,7\n,9\n", "21"),
        ("item,n\npen,5\n,12\ncup,17\n", "34"),
        ("day,total\nMon,1\nTue,2\nWed,3\n", "6"),
    ],
)
def test_other_rows_are_no_totals(ask: Ask, table: str, total: str) -> None:
    """Neither the word nor the number is enough."""
    name = next(name for name in ("liters", "total", "n") if name in table.split("\n", 1)[0])

    assert ask(table, f"SELECT SUM({name}) FROM data") == total


def test_a_label_that_is_also_a_value_needs_the_place(ask: Ask) -> None:
    table = "shop,liters\nTotal,30\nShell,40\nTotal,70\n"
    refused = ask(table, "SELECT SUM(liters) FROM data")

    assert "WHERE rowid NOT IN (3)." in refused
    assert ask(table, "SELECT SUM(liters) FROM data WHERE rowid NOT IN (3)") == "70"
