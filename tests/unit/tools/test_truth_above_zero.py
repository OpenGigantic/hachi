"""BB-1118: with TRUE, FALSE, and TRUE, three rows were above 0, and none was in (1)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_BILLS = "id,paid\n1,TRUE\n2,FALSE\n3,TRUE\n"
_UNPAID = "id,paid\n1,FALSE\n2,FALSE\n"
_NUMBERS = "id,paid\n1,1\n2,0\n3,1\n"
_COUNT = "SELECT COUNT(*) FROM data WHERE "


@pytest.mark.parametrize(
    ("condition", "count"),
    [
        ("paid > 0", 2),
        ("0 < paid", 2),
        ("paid >= 1", 2),
        ("paid < 1", 1),
        ("paid IN (1)", 2),
        ("paid IN (0, 1)", 3),
        ("paid IN (TRUE)", 2),
        ("paid NOT IN (0)", 2),
        ("id < 9 AND paid > 0", 2),
    ],
)
def test_a_text_for_yes_is_no_number(ask: Ask, condition: str, count: int) -> None:
    refused = ask(_BILLS, _COUNT + condition)

    assert "paid has texts such as 'TRUE' and 'FALSE'" in refused
    assert "Compare the text, as in paid = 'TRUE'" in refused
    assert ask(_NUMBERS, _COUNT + condition) == str(count)


def test_a_text_for_yes_with_another_name_is_no_number(ask: Ask) -> None:
    sql = "WITH t AS (SELECT {} AS p FROM data) SELECT COUNT(*) FROM t WHERE p > 0"

    assert "p has texts such as 'TRUE' and 'FALSE'" in ask(_BILLS, sql.format("paid"))
    assert ask(_BILLS, sql.format("paid = 'TRUE'")) == "2"


@pytest.mark.parametrize(
    ("table", "condition", "count"),
    [
        (_BILLS, "paid IN ('TRUE')", 2),
        (_BILLS, "paid IN (1, 'TRUE')", 2),
        (_BILLS, "(paid = 'TRUE') > 0", 2),
        (_BILLS, "id > 1", 2),
        (_BILLS, "id IN (0, 1) AND paid = 'TRUE'", 1),
        (_BILLS, "1 < id AND paid = 'TRUE'", 1),
        (_UNPAID, "paid IN (1)", 0),
        (_UNPAID, "paid IN (TRUE)", 0),
    ],
)
def test_other_conditions_beside_a_truth_value_are_answered(
    ask: Ask, table: str, condition: str, count: int
) -> None:
    assert ask(table, _COUNT + condition) == str(count)
