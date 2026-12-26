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
_ALL_PAID = "id,paid\n1,TRUE\n2,TRUE\n"
_GRADES = "id,grade\n1,A\n2,B\n"
_SOME_MARKED = "id,marked\n1,x\n2,(none)\n"
_ORDERS = "order_id,customer,shipped\n1,Ana,TRUE\n2,Bo,FALSE\n3,Cy,TRUE\n"
_ITEMS = "order_id,shipped\n1,3\n2,0\n3,5\n"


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


@pytest.mark.parametrize(
    ("table", "condition", "count"),
    [
        (_ALL_PAID, "paid > 0", 2),
        (_ALL_PAID, "paid >= 1", 2),
        (_ALL_PAID, "paid < 1", 0),
        (_ALL_PAID, "paid NOT IN (0)", 2),
        (_ALL_PAID, "paid IN (0)", 0),
        (_BILLS, "id = 1 AND paid > 0", 1),
        (_GRADES, "grade > 0", 2),
        (_GRADES, "grade IN (0, 1)", 0),
        (_SOME_MARKED, "marked > 0", 1),
    ],
)
def test_an_answer_that_is_right_anyway_is_given(
    ask: Ask, table: str, condition: str, count: int
) -> None:
    """BB-1126: it was refused, although the text makes no difference in these rows."""
    assert ask(table, _COUNT + condition) == str(count)


@pytest.mark.parametrize(
    ("condition", "rows"),
    [
        ("i.shipped > 0", "Ana | 3 / Cy | 5"),
        ("0 < i.shipped", "Ana | 3 / Cy | 5"),
        ("i.shipped >= 1 AND o.shipped = 'TRUE'", "Ana | 3 / Cy | 5"),
        ("i.shipped IN (0, 1)", "Bo | 0"),
    ],
)
def test_the_numbers_of_another_file_are_no_truth_values(
    ask: Ask, condition: str, rows: str
) -> None:
    """BB-1126: only the name of the column was compared, and not its table."""
    sql = (
        'SELECT o.customer, i.shipped FROM data o JOIN "items.csv" i ON i.order_id = o.order_id '
        "WHERE "
    )

    assert ask(_ORDERS, sql + condition, items=_ITEMS) == rows
    assert "shipped has texts such as 'TRUE' and 'FALSE'" in ask(
        _ORDERS, sql + "o.shipped > 0", items=_ITEMS
    )
