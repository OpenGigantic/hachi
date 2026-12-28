"""BB-994: a number without a unit had none anymore if a second column had it, too."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_GOODS = "item,weight,price\na,500 g,$3\nb,2,2\nc,750 g,$4\nd,300 g,$5\n"
_WORK = "name,duration,break\nAnn,45 min,1 h\nBob,90,2 h\nCid,30 min,90\nDan,60 min,3 h\n"
_RECIPES = "task,prep,cook\nSoup,10 min,1 h\nCake,2,2\nStew,15 min,3 h\nRice,5 min,1 h\n"
_GRAMS = "SUM(to_number(weight, 'g'))"


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_GOODS, f"SELECT {_GRAMS} FROM data", "1552"),
        (_GOODS, f"SELECT {_GRAMS}, SUM(to_number(price)) FROM data", "1552 | 14"),
        (_WORK, "SELECT SUM(to_number(duration, 'min')) FROM data", "225"),
        (_WORK, "SELECT SUM(to_number(duration)) FROM data", "225"),
        (_RECIPES, "SELECT SUM(to_number(prep, 'min')) FROM data", "32"),
        (_RECIPES, "SELECT SUM(to_number(cook, 'h')) FROM data", "7"),
        (_RECIPES, "SELECT SUM(to_number(cook, 'min')) FROM data", "420"),
    ],
)
def test_the_column_of_the_question_tells_the_unit(
    ask: Ask, table: str, sql: str, rows: str
) -> None:
    assert ask(table, sql) == rows


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(to_number(prep, 'min') + to_number(cook, 'min')) FROM data",
        "WITH t(what, a, b) AS (SELECT * FROM data) SELECT SUM(to_number(b, 'min')) FROM t",
    ],
)
def test_a_number_that_means_two_things_is_not_guessed(ask: Ask, sql: str) -> None:
    """The cake is prepared for 2 minutes and baked for 2 hours."""
    refused = ask(_RECIPES, sql)

    assert "'2' has no unit" in refused
    assert "Ask about one of them at a time" in refused
