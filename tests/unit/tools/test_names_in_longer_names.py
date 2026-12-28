"""BB-1017: the total of an invoice was refused, because "Unit Price" has the word Unit in it."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_INVOICES = (
    "Invoice,Item,Qty,Unit,Unit Price,Paid,Amount Paid\n"
    "2025-01,Oak board,12,pcs,18.50,yes,222\n2025-01,Screws,3,box,7.20,yes,21.6\n"
    "2025-02,Paint,5,can,24.00,no,0\n2025-02,Brush,4,pcs,3.75,no,5\n"
)
_PRICES = "Item,Unit,Net Unit Price,Price per Unit\nTea,box,2,3\nJam,jar,4,5\n"


@pytest.mark.parametrize(
    ("table", "calculation", "rows"),
    [
        (_INVOICES, 'SUM(Qty * "Unit Price")', "378.6"),
        (_INVOICES, "SUM(Qty * [Unit Price])", "378.6"),
        (_INVOICES, "SUM(Qty * `Unit Price`)", "378.6"),
        (_INVOICES, 'SUM(Qty * data."Unit Price")', "378.6"),
        (_INVOICES, 'SUM(1 + "Amount Paid")', "252.6"),
        (_INVOICES, 'SUM("Amount Paid" + Qty)', "272.6"),
        (_INVOICES, 'SUM(Qty) AS "Paid / Unit"', "24"),
        (_PRICES, 'SUM("Price per Unit" * 2)', "16"),
        (_PRICES, 'SUM(2 * "Net Unit Price")', "12"),
        (_PRICES, 'SUM("Net Unit Price" + "Price per Unit")', "14"),
    ],
)
def test_a_name_with_another_one_in_it_is_a_number(
    ask: Ask, table: str, calculation: str, rows: str
) -> None:
    assert ask(table, f"SELECT {calculation} FROM data") == rows


@pytest.mark.parametrize("name", ["Paid", '"Paid"', "[Paid]", "`Paid`", "data.Paid", 'data."Paid"'])
def test_the_name_itself_is_still_found(ask: Ask, name: str) -> None:
    refused = ask(_INVOICES, f'SELECT SUM({name} * "Unit Price") FROM data')

    assert "Paid has texts such as 'yes' and 'no'" in refused
