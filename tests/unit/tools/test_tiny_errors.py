"""BB-1033: 10.10 and 1.92 weren't 12.02, and a shift from 8:10 to 16:10 wasn't 8 hours."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_BILLS = (
    "id,net,tax,total\n1,0.10,0.20,0.30\n2,1.10,2.20,3.30\n3,5.00,1.00,6.50\n4,19.99,3.00,22.99\n"
)
_SHIFTS = (
    "id,name,start,stop\n1,Ann,08:00,16:00\n2,Ben,08:10,16:10\n"
    "3,Cem,07:20,15:20\n4,Dua,09:00,17:30\n5,Eva,08:40,16:40\n"
)
_LENGTH = "to_number(stop) - to_number(start)"


@pytest.mark.parametrize(
    ("table", "sql", "value", "rows"),
    [
        (_BILLS, "SELECT id FROM data WHERE {} <> total", "net + tax", "3"),
        (_BILLS, "SELECT COUNT(*) FROM data WHERE {} = 0", "total - net - tax", "3"),
        (_BILLS, "SELECT id FROM data WHERE {} >= tax ORDER BY id", "total - net", "1 / 2 / 3 / 4"),
        (_BILLS, "SELECT SUM(CAST({} AS INTEGER)) FROM data", "net * 100", "2619"),
        (_SHIFTS, "SELECT id FROM data WHERE {} = 8", _LENGTH, "1 / 2 / 3 / 5"),
        (_SHIFTS, "SELECT id FROM data WHERE {} > 8", _LENGTH, "4"),
        (_SHIFTS, "SELECT COUNT(DISTINCT {}) FROM data", _LENGTH, "2"),
        (
            _SHIFTS,
            "SELECT name FROM data ORDER BY {} DESC, name LIMIT 3",
            _LENGTH,
            "Dua / Ann / Ben",
        ),
        (
            _SHIFTS,
            "SELECT id, RANK() OVER (ORDER BY {} DESC) AS place FROM data ORDER BY id",
            _LENGTH,
            "1 | 2 / 2 | 2 / 3 | 2 / 4 | 1 / 5 | 2",
        ),
        (
            _SHIFTS,
            f"WITH t AS (SELECT {_LENGTH} AS h FROM data) SELECT COUNT(*) FROM t WHERE {{}} <= 8",
            "h",
            "4",
        ),
        (
            _SHIFTS,
            f"SELECT COUNT(*) FROM (SELECT {_LENGTH} AS h FROM data GROUP BY {{}})",
            "h",
            "2",
        ),
        (
            _SHIFTS,
            "SELECT COUNT(*) FROM (SELECT {}, COUNT(*) FROM data GROUP BY 1)",
            _LENGTH,
            "2",
        ),
    ],
)
def test_the_last_digits_of_a_calculation_change_nothing(
    ask: Ask, table: str, sql: str, value: str, rows: str
) -> None:
    better = f"ROUND({value}, 6)"

    refused = ask(table, sql.format(value))

    assert "Computers store most decimals with a tiny error" in refused
    assert f"Write {better} there." in refused
    assert ask(table, sql.format(better)) == rows


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_BILLS, "SELECT SUM(net) + SUM(tax) FROM data", "32.59"),
        (_BILLS, "SELECT id FROM data WHERE net + tax > 6 ORDER BY id", "4"),
        (_BILLS, "SELECT id FROM data ORDER BY net + tax DESC LIMIT 1", "4"),
        (_BILLS, "SELECT id FROM data WHERE ABS(net + tax - total) > 0.01", "3"),
        (_SHIFTS, f"SELECT COUNT(*) FROM data WHERE ROUND({_LENGTH}, 2) = 8", "4"),
        (_SHIFTS, f"SELECT name FROM data WHERE {_LENGTH} > 8.2", "Dua"),
        ("id,part\n1,0.0000001\n2,0.0000002\n", "SELECT id FROM data WHERE part * 2 > 3e-7", "2"),
    ],
)
def test_other_calculations_are_answered(ask: Ask, table: str, sql: str, rows: str) -> None:
    assert ask(table, sql) == rows


def test_two_values_are_rounded_together(ask: Ask) -> None:
    table = "id,a,b,c,d\n1,0.1,0.2,0.4,0.1\n2,0.7,0.1,0.9,0.1\n"

    refused = ask(table, "SELECT id FROM data WHERE a + b = c - d AND id * 1.0 > 0")

    assert "ROUND(a + b, 6)" in refused or "ROUND(c - d, 6)" in refused
