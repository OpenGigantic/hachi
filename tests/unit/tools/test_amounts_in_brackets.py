"""BB-904: amounts below zero as accountants write them, with the currency outside the brackets."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_AMOUNTS = (1200.5, -300, 950, -1500, 80, -9.5)  # 421
_WAYS = ["$ (#)", "$(#)", "(#) €", "(#) USD", "($#)", "(#)", "-$ (#)"]


def _write(way: str) -> str:
    """Return a table whose amounts have brackets only if they are below zero."""
    plain = way.translate(str.maketrans("", "", "()-"))
    cells = (
        (way if amount < 0 else plain).replace("#", f"{abs(amount):,.2f}") for amount in _AMOUNTS
    )
    return "".join(["month,profit\n", *(f'{n},"{cell}"\n' for n, cell in enumerate(cells, 1))])


@pytest.mark.parametrize("way", _WAYS)
def test_an_amount_in_brackets_is_below_zero(ask: Ask, way: str) -> None:
    """``$ (300.00)`` counted as 300, so a loss was added to the profit."""
    table = _write(way)

    assert ask(table, "SELECT SUM(to_number(profit)) FROM data") == "421"
    losses = "SELECT month FROM data WHERE to_number(profit) < 0 ORDER BY month"
    assert ask(table, losses) == "2 / 4 / 6"
    assert ask(table, "SELECT month FROM data ORDER BY profit") == "4 / 2 / 6 / 5 / 3 / 1"


@pytest.mark.parametrize("way", ["$ (#)", "(#) €"])
def test_brackets_are_not_counted_as_a_minus_twice(ask: Ask, way: str) -> None:
    signed = "CASE WHEN profit LIKE '%(%' THEN -to_number(profit) ELSE to_number(profit) END"

    refused = ask(_write(way), f"SELECT SUM({signed}) FROM data")

    assert "to_number(profit) is already -300" in refused


@pytest.mark.parametrize("cell", ["12 (3)", "(1) 200", "Net (300)"])
def test_a_note_in_brackets_makes_no_amount(ask: Ask, cell: str) -> None:
    table = f'id,note\n1,"{cell}"\n2,"{cell}"\n'

    assert ask(table, "SELECT DISTINCT note FROM data") == cell
