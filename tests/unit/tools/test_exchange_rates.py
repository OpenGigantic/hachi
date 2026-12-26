"""BB-993: a rate for each currency by its code was refused, as pln in small letters is no unit."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_PRICES = "shop,country,price\nA,DE,100 EUR\nB,PL,430 PLN\nC,SE,1200 SEK\nD,DE,50 EUR\n"
_CANADA = "shop,price\nA,$100\nB,CAD 200\nD,$50\n"


@pytest.mark.parametrize(
    ("rate", "total"),
    [
        ("IIF(price LIKE '%PLN', 0.23, IIF(price LIKE '%SEK', 0.09, 1))", "356.9"),
        ("IIF(price LIKE '%pln', 0.23, IIF(price LIKE '%sek', 0.09, 1))", "356.9"),
        ("IIF(instr(price, 'PLN') > 0, 0.23, IIF(instr(price, 'SEK') > 0, 0.09, 1))", "356.9"),
        ("CASE WHEN price LIKE '%PLN%' THEN 0.23 WHEN price LIKE '%SEK%' THEN 0.09 ELSE 1 END",
         "356.9"),
        ("CASE Unit_Of(price) WHEN 'PLN' THEN 0.23 WHEN 'SEK' THEN 0.09 ELSE 1 END", "356.9"),
    ],
)  # fmt: skip
def test_a_rate_for_each_currency_is_right(ask: Ask, rate: str, total: str) -> None:
    assert ask(_PRICES, f"SELECT ROUND(SUM(to_number(price) * {rate}), 2) FROM data") == total


def test_dollars_of_two_countries(ask: Ask) -> None:
    converted = "CASE WHEN price LIKE 'CAD%' THEN to_number(price) * 0.73 ELSE to_number(price) END"

    assert ask(_CANADA, f"SELECT SUM({converted}) FROM data") == "296"


@pytest.mark.parametrize(
    "factor",
    [
        "1",
        "CASE country WHEN 'DE' THEN 1.19 WHEN 'PL' THEN 1.23 ELSE 1.25 END",
        "CASE WHEN price LIKE '%PLN' THEN 0.23 ELSE 1 END",
        "CASE WHEN shop = 'sek' THEN 0.09 ELSE 1 END",
    ],
)
def test_a_currency_without_a_rate_is_asked_about(ask: Ask, factor: str) -> None:
    """The Swedish crowns are added to the euros as they are."""
    refused = ask(_PRICES, f"SELECT SUM(to_number(price) * {factor}) FROM data")

    assert "which can't be added up" in refused
