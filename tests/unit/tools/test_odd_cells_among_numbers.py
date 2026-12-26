"""BB-932: one cell like "180 bol." switched off all checks of a column of numbers."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SOLD = (120, 95, 310, 142, 88, 64, 210, 400, 175, 96, "180 bol.")
_FEES = ("€ 1.249,00", "€ 329,95", 199, "?", "€ 849", "€ 99,00 p/j", *("€ 64,95",) * 6)
_HOUSES = (1, 2, 3, 4, 10, 11, 12, "12a", 13, 14, 15)


def _table(cells: tuple[int | str, ...]) -> str:
    return "id;c\n" + "".join(f"{number};{cell}\n" for number, cell in enumerate(cells, 1))


@pytest.mark.parametrize(
    ("sql", "right"),
    [
        ("SELECT id FROM data ORDER BY {} DESC LIMIT 1", "8"),
        ("SELECT MAX({}) FROM data", "400"),
        ("SELECT COUNT(*) FROM data WHERE {} >= 180", "3"),
    ],
)
@pytest.mark.parametrize("odd", ["180 bol.", "ca. 180", "180 (reservados)", "180?"])
def test_an_odd_cell_does_not_change_the_order(ask: Ask, odd: str, sql: str, right: str) -> None:
    """The most tickets were 96, because 400 is a text beside "180 bol."."""
    table = _table((*_SOLD[:-1], odd))

    assert "Use to_number(c)" in ask(table, sql.replace("{}", "c"))
    answer = ask(table, sql.replace("{}", "to_number(c)"))
    assert answer == f"{right} / to_number found no number in {odd!r}, so they weren't counted."


def test_the_word_beside_an_odd_cell_is_still_no_price(ask: Ask) -> None:
    refused = ask(_table(_FEES), "SELECT COUNT(*) FROM data WHERE c IS NULL")

    assert "'?' in c is no number" in refused


@pytest.mark.parametrize(
    ("sql", "row"),
    [
        ("SELECT COUNT(c) FROM data", "11"),
        ("SELECT COUNT(*) FROM data WHERE c IS NULL", "0"),
        ("SELECT id FROM data WHERE c = '12a'", "8"),
        ("SELECT id FROM data WHERE c = '12'", "7"),
        ("SELECT MAX(CAST(c AS TEXT)) FROM data", "4"),
    ],
)
def test_an_odd_cell_is_a_value(ask: Ask, sql: str, row: str) -> None:
    assert ask(_table(_HOUSES), sql) == row


def test_many_odd_cells_make_a_column_of_texts(ask: Ask) -> None:
    rooms = _table(("101", "12a", "7", "B3", "1020", "33"))

    assert ask(rooms, "SELECT MAX(c) FROM data") == "B3"
