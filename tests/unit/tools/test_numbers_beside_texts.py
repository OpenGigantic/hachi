"""BB-1004: a text beside a number was missed as a second limit, and seen where there was none."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SHIFTS = "day,dauer\nMo,0:45\nTu,1:30\nWe,0:50\nTh,2:15\nFr,1:00\n"
_ITEMS = "id,item,price,code\n1,Tea,$4.50,A1\n2,Jam,$3.20,B22\n3,Tea,$4.50,C3\n4,Egg,$1.00,D41\n"
_HOURS = "SELECT day FROM data WHERE to_number(dauer, 'h:mm')"


@pytest.mark.parametrize(
    ("condition", "advice", "right", "rows"),
    [
        ("BETWEEN 0.5 AND '1:00'", "1 for '1:00'", "BETWEEN 0.5 AND 1", "Mo / We / Fr"),
        (
            "BETWEEN to_number('0:30', 'h:mm') AND '1:00'",
            "1 for '1:00'",
            "BETWEEN to_number('0:30', 'h:mm') AND 1",
            "Mo / We / Fr",
        ),
        ("IN (0.75, '1:30')", "1.5 for '1:30'", "IN (0.75, 1.5)", "Mo / Tu"),
        ("NOT IN (0.75, 1, '1:30')", "1.5 for '1:30'", "NOT IN (0.75, 1, 1.5)", "We / Th"),
        ("BETWEEN '0:45' AND 1", "0.75 for '0:45'", "BETWEEN 0.75 AND 1", "Mo / We / Fr"),
    ],
)
def test_each_text_beside_a_number_is_found(
    ask: Ask, condition: str, advice: str, right: str, rows: str
) -> None:
    """Every number is below every text, so the upper limit of '1:00' was none."""
    assert advice in ask(_SHIFTS, f"{_HOURS} {condition}")
    assert ask(_SHIFTS, f"{_HOURS} {right}") == rows


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT COUNT(*) FROM data WHERE printf('%.2f', to_number(price)) = '4.50'", "2"),
        ("SELECT id FROM data WHERE SUBSTR(code, LENGTH(code)) = '1'", "1 / 4"),
        ("SELECT item FROM data GROUP BY item HAVING printf('%d', COUNT(*)) = '2'", "Tea"),
        ("SELECT id FROM data WHERE '1' = SUBSTR(code, LENGTH(code))", "1 / 4"),
    ],
)
def test_a_text_made_from_a_number_is_a_text(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_ITEMS, sql) == rows


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT item FROM data GROUP BY item HAVING MAX(to_number(price)) > '4'",
        "SELECT item FROM data GROUP BY item HAVING (COUNT(*)) = '2'",
        "SELECT id FROM data WHERE '4' < (to_number(price))",
    ],
)
def test_a_number_in_brackets_stays_a_number(ask: Ask, sql: str) -> None:
    assert "SQLite puts every number below every text" in ask(_ITEMS, sql)
