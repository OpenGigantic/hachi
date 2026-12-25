"""BB-995: a share of the rows that are done was 0, because no text is true."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_TASKS = "id,task,done,hours\n1,Paint,TRUE,2\n2,Clean,FALSE,3\n3,Cook,TRUE,1\n4,Shop,FALSE,4\n"
_COUNTED = "(SELECT COUNT(*) FROM data WHERE {})"


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT {_COUNTED} * 100.0 / COUNT(*) FROM data",
        f"SELECT 100.0 * {_COUNTED} / (SELECT COUNT(*) FROM data)",
        f"SELECT {_COUNTED} FROM data LIMIT 1",
        f"SELECT {_COUNTED} > 1",
        "SELECT COUNT(*) FROM data WHERE hours > (SELECT AVG(hours) FROM data WHERE {}) * 1.5",
        "SELECT COUNT(*) FROM data WHERE id IN (SELECT id FROM data WHERE hours > 1 AND {})",
        f"WITH t AS (SELECT done = 'TRUE' AS done FROM data) SELECT SUM(done), {_COUNTED} FROM t",
        f"WITH t AS (SELECT done = 'TRUE' AS ok FROM data) SELECT SUM(ok), {_COUNTED} FROM t",
        "SELECT (SELECT COUNT(*) FROM data WHERE hours BETWEEN 1 AND 3 AND {}) * 25",
        "SELECT COUNT(*) FILTER (WHERE d) FROM (SELECT {} AS d FROM data)",
        f"SELECT {_COUNTED} - COUNT(*) FROM data".replace("{}", "NOT {}"),
    ],
)
def test_a_text_in_an_inner_question_is_not_true(ask: Ask, sql: str) -> None:
    refused = ask(_TASKS, sql.format("done"))

    assert "SQLite takes no text for true" in refused
    assert "Error" not in ask(_TASKS, sql.format("done = 'TRUE'"))


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT (SELECT COUNT(*) FROM data WHERE (done) = 'TRUE') * 25.0", "50"),
        ("SELECT (SELECT COUNT(*) FROM data WHERE done LIKE 'true') * 25.0", "50"),
        ("SELECT (SELECT COUNT(*) FROM data WHERE id IN (1, 2) AND lower(done) = 'true') + 1", "2"),
        (
            "SELECT (SELECT SUM(ok) FROM (SELECT done = 'TRUE' AS ok FROM data) WHERE ok) * 2",
            "4",
        ),
        ("SELECT COUNT(*) FROM data WHERE ('G' BETWEEN 'A' AND done)", "2"),
        ("SELECT COUNT(*) FROM data WHERE 'G' BETWEEN 'A' AND done AND hours > 1", "1"),
        ("SELECT task FROM data WHERE id = (SELECT MAX(id) FROM data WHERE 'TRUE' = done)", "Cook"),
    ],
)
def test_a_text_that_is_compared_is_answered(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_TASKS, sql) == rows
