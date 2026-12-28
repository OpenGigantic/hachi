"""BB-986: a check of Hachi's own must not turn a question that runs into an SQL error."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SALES = "region,seller,amount\nNorth,Ann,5\nNorth,Bob,9\nSouth,Cid,4\nSouth,Dan,3\n"
_TASKS = "id,who,done\n1,Ann,TRUE\n2,Bob,FALSE\n3,Ann,TRUE\n4,Cid,FALSE\n"


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (
            _SALES,
            "SELECT t.region, t.seller, t.amount FROM (SELECT *, ROW_NUMBER() OVER "
            "(PARTITION BY region ORDER BY amount DESC) AS rn FROM data) t WHERE t.rn = 1",
            "North | Bob | 9 / South | Cid | 4",
        ),
        (
            _TASKS,
            "WITH t AS (SELECT id, done = 'TRUE' AS done FROM data) "
            "SELECT COUNT(*) FROM t WHERE t.done = 1",
            "2",
        ),
        (
            _TASKS,
            "SELECT t.who, t.n FROM (SELECT who, SUM(done = 'TRUE') AS n FROM data GROUP BY who) t "
            "WHERE t.n = 0 ORDER BY 1",
            "Bob | 0 / Cid | 0",
        ),
    ],
)
def test_a_name_behind_that_of_its_table_can_be_one(
    ask: Ask, table: str, sql: str, rows: str
) -> None:
    assert ask(table, sql) == rows


def test_a_text_for_yes_is_still_found_behind_the_name_of_its_table(ask: Ask) -> None:
    refused = ask(_TASKS, "SELECT COUNT(*) FROM (SELECT done AS d FROM data) x WHERE x.d = 1")

    assert "SQLite takes no text for true" in refused
    assert "SUM(x.d = 'TRUE')" in refused


def test_a_question_as_deep_as_sqlite_allows_is_answered(ask: Ask) -> None:
    """The check puts a function into it, and with that, it would be too deep."""
    with closing(sqlite3.connect(":memory:")) as db:
        deepest = db.getlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH)
    terms = " OR ".join(["x.d = 1"] * (deepest - 3))
    sql = f"SELECT COUNT(*) FROM (SELECT who AS d FROM data) x WHERE {terms} OR x.d = 'Ann'"

    assert ask(_TASKS, sql) == "2"
