"""BB-1023: ``to_number`` showed 8.14 for ``08.14``, and 7.45 among the hours of other times."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_PADDED = "Trip,Beginn\nT0,08.14\nT1,20.00\nT2,09.07\n"
_AMONG_COLONS = "Name,Start\nAnna,8:15\nBen,7:50\nCem,7.45\nDora,9:00\nEli,8:45\nFay,9:15\n"
_HOURS = "7.30 h", "6.45 h", "8.00 h", "9.15 h"
_WITH_H = "Name,Beginn\n" + "".join(f"P{n},{cell}\n" for n, cell in enumerate(_HOURS))

_NUMBERS = "Name,Beginn,Ende\nA,8.45,11.30\nB,6.30,9.45\nC,11.45,21.00\nD,8.15,14.00\n"


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (
            _PADDED,
            "SELECT Trip, to_number(Beginn) AS h FROM data",
            "T0 | 8.23333333333333 / T1 | 20 / T2 | 9.11666666666667",
        ),
        (_WITH_H, "SELECT MIN(to_number(Beginn)) FROM data", "6.75"),
        (_NUMBERS, "SELECT MIN(to_number(Beginn)) FROM data", "6.5"),
    ],
)
def test_a_time_with_a_point_isnt_shown_as_a_number(
    ask: Ask, table: str, sql: str, rows: str
) -> None:
    advice = "to_number(Beginn, 'h:mm')"

    assert f"Use {advice} for the hours" in ask(table, sql)
    assert ask(table, sql.replace("to_number(Beginn)", advice)) == rows


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_PADDED, "SELECT Trip, Beginn FROM data", "T0 | 08.14 / T1 | 20.00 / T2 | 09.07"),
        (_PADDED, "SELECT to_number(Beginn) FROM data WHERE Trip = 'T1'", "20"),
        (_PADDED, "SELECT Trip FROM data ORDER BY to_number(Beginn) LIMIT 1", "T0"),
        (_PADDED, "SELECT MIN(to_number(Beginn, '.')) FROM data", "8.14"),
        (_AMONG_COLONS, "SELECT MIN(to_number(Start)) FROM data", "7.75"),
        (
            _AMONG_COLONS,
            "SELECT Name, to_number(Start) AS h FROM data WHERE Name IN ('Anna', 'Cem')",
            "Anna | 8.25 / Cem | 7.75",
        ),
        (
            _AMONG_COLONS,
            "SELECT 'first', MIN(to_number(Start)) FROM data "
            "UNION ALL SELECT 'last', MAX(to_number(Start)) FROM data",
            "first | 7.75 / last | 9.25",
        ),
        (_AMONG_COLONS, "SELECT MAX(to_number(Start)) FROM data", "9.25"),
        (_NUMBERS, "SELECT MIN(Beginn), MAX(Beginn) FROM data", "6.3 | 11.45"),
        ("Item,From\nTea,7.30\nRice,8.45\n", 'SELECT MIN(to_number("From")) FROM data', "7.3"),
        ("Item,Price\nTea,07.30\nRice,08.45\n", "SELECT MIN(to_number(Price)) FROM data", "7.3"),
    ],
)
def test_other_numbers_with_a_point_are_shown(ask: Ask, table: str, sql: str, rows: str) -> None:
    """So are times that have a colon in the other cells of their column."""
    assert ask(table, sql) == rows
