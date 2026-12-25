"""BB-1034: 20% tax on 100 was 2,000."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_ITEMS = "Item,Net,VAT,Discount\nA,100,20%,10%\nB,200,7%,0%\nC,50,20%,50%\n"


@pytest.mark.parametrize(
    ("sql", "changes", "rows"),
    [
        ("SELECT Net * VAT FROM data", {"VAT": "to_number(VAT)"}, "20 / 14 / 10"),
        (
            "SELECT Net * to_number(VAT) FROM data",
            {"to_number(VAT)": "to_number(VAT)"},
            "20 / 14 / 10",
        ),
        (
            "SELECT SUM(Net * (1 - to_number(Discount))) FROM data",
            {"to_number(Discount)": "to_number(Discount)"},
            "315",
        ),
        (
            "SELECT Net * (1 - to_number(Discount)) * (1 + VAT) FROM data WHERE Item = 'A'",
            {"to_number(Discount)": "to_number(Discount)", "VAT": "to_number(VAT)"},
            "108",
        ),
        (
            "WITH t AS (SELECT Net, to_number(VAT) AS pc FROM data) SELECT SUM(Net * pc) FROM t",
            {"pc": "pc"},
            "44",
        ),
    ],
)
def test_a_percentage_as_a_factor_is_divided(
    ask: Ask, sql: str, changes: dict[str, str], rows: str
) -> None:
    advice = " and ".join(f"{new} / 100.0 in place of {old}" for old, new in changes.items())

    assert f"as a factor. Write {advice}." in ask(_ITEMS, sql)

    before, _, last = sql.rpartition("SELECT")
    for old, new in changes.items():
        last = last.replace(old, f"{new} / 100.0")
    assert ask(_ITEMS, f"{before}SELECT{last}") == rows


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT Net * VAT / 100 FROM data", "20 / 14 / 10"),
        ("SELECT Net * (100 + to_number(VAT)) * 0.01 FROM data", "120 / 214 / 60"),
        ("SELECT SUM(Net * to_number(VAT)) / SUM(Net) FROM data", "12.5714285714286"),
        ("SELECT to_number(VAT) + to_number(Discount) FROM data", "30 / 7 / 70"),
        ("SELECT to_number(VAT) * 1.0 FROM data WHERE Item = 'B'", "7"),
        ("SELECT Item FROM data ORDER BY Net * to_number(VAT) DESC", "A / B / C"),
        ("SELECT COUNT(*) - 1 FROM data WHERE to_number(VAT) > 7", "1"),
    ],
)
def test_other_uses_of_a_percentage_are_answered(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_ITEMS, sql) == rows
