"""BB-1043: 1.5 kg of 7 kg and 500 g were added up as 1507 without a word."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_GOODS = (
    "Kind,Weight,Pieces,Price per kg\nA,500 g,2,$1.00\nA,750 g,2,$2.00\nA,250 g,4,$4.00\n"
    "B,2 kg,1,$3.00\nB,5 kg,3,$5.00\n"
)
_READ = "to_number(Weight)"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (f"SELECT Kind, SUM({_READ}) AS weight FROM data GROUP BY Kind", "A | 1500 / B | 7000"),
        (
            f"SELECT Kind, SUM({_READ}) FROM data WHERE Weight <> '-' GROUP BY Kind",
            "A | 1500 / B | 7000",
        ),
        (f"SELECT SUM(DISTINCT {_READ}) FROM data", "8500"),
        (f"SELECT SUM(CASE WHEN {_READ} > 600 THEN 1 END) FROM data", "3"),
        (f"SELECT SUM(CASE WHEN {_READ} > 600 THEN Pieces END) FROM data", "6"),
        (
            "WITH c(k, w) AS (SELECT Kind, Weight FROM data) "
            "SELECT k, SUM(to_number(w)) FROM c GROUP BY k",
            "A | 1500 / B | 7000",
        ),
        (f'SELECT SUM(to_number("Price per kg") * {_READ}) / 1000 FROM data', "34"),
    ],
)
def test_the_advice_gives_one_unit(ask: Ask, sql: str, rows: str) -> None:
    refused = ask(_GOODS, sql)

    assert "to_number(Weight, 'g')" in refused
    better = sql.replace("to_number(w)", "to_number(w, 'g')")
    assert ask(_GOODS, better.replace(_READ, "to_number(Weight, 'g')")) == rows


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (f"SELECT unit_of(Weight), SUM({_READ}) FROM data GROUP BY 1", "g | 1500 / kg | 7"),
        ("SELECT Kind, SUM(Pieces) FROM data GROUP BY Kind", "A | 8 / B | 4"),
    ],
)
def test_other_sums_are_answered(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_GOODS, sql) == rows
