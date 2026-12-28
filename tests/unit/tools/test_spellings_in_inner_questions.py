"""BB-1006: a text in ``IN (SELECT ...)`` was taken for one in a list, and never checked."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_ORDERS = (
    "id,customer,city,amount\n1,Ann,Berlin,100\n2,Bob,Paris,50\n3,Cid,berlin,30\n4,Ann,Rome,20\n"
    "5,Dan,Rome,70\n"
)
_INNER = "(SELECT customer FROM data WHERE city {})"


@pytest.mark.parametrize("space", [" ", ""])
@pytest.mark.parametrize(
    ("question", "rows"),
    [
        ("SELECT SUM(amount) FROM data WHERE customer IN{}", "150"),
        ("SELECT DISTINCT customer FROM data WHERE customer NOT IN{}", "Bob / Dan"),
        ("SELECT SUM(amount) FROM data WHERE customer IN{} AND id > 1", "50"),
    ],
)
def test_a_text_in_an_inner_question_is_checked(
    ask: Ask, caplog: pytest.LogCaptureFixture, question: str, rows: str, space: str
) -> None:
    one, both = (space + _INNER.format(each) for each in ("= 'berlin'", "IN ('berlin', 'Berlin')"))

    assert "use city IN ('berlin', 'Berlin')" in ask(_ORDERS, question.format(one))
    assert ask(_ORDERS, question.format(both)) == rows
    assert not caplog.records


def test_a_text_in_a_list_is_still_added_to_the_list(ask: Ask) -> None:
    sql = "SELECT SUM(amount) FROM data WHERE city IN ('berlin', 'Rome')"

    assert "add 'Berlin' to the list" in ask(_ORDERS, sql)
