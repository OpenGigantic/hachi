"""BB-1041: ``item <> 'Monitor 27"'`` behind a column switched the checks for it off."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_ITEMS = (
    'item,vat,qty,weight\n"Monitor 27""",20%,2,3 kg\n"Screen 24""",10%,n/a,2 kg\n'
    "Mouse,20%,3,90 g\nCable,5%,1,50 g\n"
)


@pytest.mark.parametrize(
    ("sql", "advice"),
    [
        ("SELECT item FROM data WHERE vat > 0.15 AND item <> 'Monitor 27\"'", "write 15 for 15%"),
        (
            "SELECT item FROM data WHERE qty = 'n/a' AND item LIKE '%24\"%'",
            "The cells of qty with 'n/a' are empty",
        ),
    ],
)
def test_an_inch_sign_in_a_text_leaves_the_checks_on(ask: Ask, sql: str, advice: str) -> None:
    assert advice in ask(_ITEMS, sql)


def test_a_sum_for_each_unit_is_answered_beside_an_inch_sign(ask: Ask) -> None:
    sql = (
        "SELECT SUM(to_number(weight)) FILTER (WHERE unit_of(weight) = 'kg'), "
        "SUM(to_number(weight)) FILTER (WHERE unit_of(weight) = 'g') "
        "FROM data WHERE item <> 'Monitor 27\"'"
    )

    assert ask(_ITEMS, sql) == "2 | 140"


def test_a_column_is_still_no_part_of_a_longer_name(ask: Ask) -> None:
    table = "Unit Price,Unit\n$2.00,n/a\n$3.00,box\n"

    rows = ask(table, 'SELECT "Unit Price" FROM data WHERE "Unit Price" <> \'5"\'')

    assert rows == "$2.00 / $3.00"


@pytest.mark.parametrize(
    ("sql", "advice"),
    [
        ('SELECT Item FROM data WHERE VAT > 0.15 AND [Size (")] > 20', "write 15 for 15%"),
        ('SELECT Item FROM data WHERE VAT > 0.15 AND `Size (")` > 20', "write 15 for 15%"),
        ("SELECT Item FROM data WHERE Qty = 'n/a' ORDER BY [Size (\")]", "Use Qty IS NULL"),
    ],
)
def test_an_inch_sign_in_a_name_leaves_the_checks_on(ask: Ask, sql: str, advice: str) -> None:
    """BB-1056: a quote alone in the name of a column switched the checks off."""
    table = 'Item,"Size ("")",VAT,Qty\nA,27,20%,2\nB,32,10%,n/a\nC,10,20%,3\nD,6,5%,1\n'

    assert advice in ask(table, sql)
