"""BB-1018: a new number was refused, because a column of texts had the same name."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_ORDERS = "id,name,paid,amount,d\n1,Ann,TRUE,10,x\n2,Ben,FALSE,20,y\n3,Cem,TRUE,30,x\n"


@pytest.mark.parametrize(
    ("question", "rows"),
    [
        (
            "WITH paid AS (SELECT SUM(amount) AS n FROM data WHERE paid = 'TRUE'), "
            "total AS (SELECT SUM(amount) AS n FROM data) "
            "SELECT 75.0 * paid.n / total.n FROM paid, total",
            "50",
        ),
        ("SELECT SUM(d.amount * d.id) FROM data d", "140"),
        ("SELECT SUM(2 * d.amount) FROM data AS d", "120"),
        (
            "WITH t AS (SELECT name, amount AS paid FROM data) SELECT name, paid * 2 FROM t",
            "Ann | 20 / Ben | 40 / Cem | 60",
        ),
        ("SELECT SUM(paid = 'TRUE') * 10 AS paid FROM data", "20"),
    ],
)
def test_a_number_with_that_name_is_answered(ask: Ask, question: str, rows: str) -> None:
    assert ask(_ORDERS, question) == rows


@pytest.mark.parametrize(
    "question",
    [
        "SELECT SUM(paid * amount) FROM data",
        "SELECT SUM(amount * data.paid) FROM data",
        "SELECT SUM(1 - paid) FROM data",
        "WITH t AS (SELECT paid AS p, amount FROM data) SELECT SUM(amount * p) FROM t",
    ],
)
def test_a_text_as_a_factor_is_still_refused(ask: Ask, question: str) -> None:
    assert "has texts such as 'TRUE' and 'FALSE'" in ask(_ORDERS, question)


def test_two_new_names_are_both_looked_at(ask: Ask) -> None:
    """The second look had the name of the first one, and SQLite didn't take it."""
    table = "id,won,home,pts\n1,yes,no,3\n2,no,yes,1\n3,yes,yes,2\n"
    question = (
        "WITH t AS (SELECT pts, won AS w, home AS h FROM data UNION ALL "
        "SELECT pts, home, won FROM data) SELECT SUM(pts * h) FROM t WHERE w = 'yes' OR pts - 1"
    )

    assert "has texts such as" in ask(table, question)
