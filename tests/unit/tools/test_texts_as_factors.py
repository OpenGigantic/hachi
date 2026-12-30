"""BB-999: hours * done was 0 for each row, because SQLite counts the text TRUE as 0."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_TASKS = "id,task,done,hours\n1,Paint,TRUE,2\n2,Clean,FALSE,3\n3,Cook,TRUE,1\n4,Shop,FALSE,4\n"


@pytest.mark.parametrize(
    ("value", "right"),
    [
        ("SUM(hours * {})", "3"),
        ("SUM({} * hours)", "3"),
        ("SUM((hours + 1) * {})", "5"),
        ("SUM(hours*{}) * 10 / SUM(hours)", "3"),
        ("SUM(CAST({} AS INTEGER))", "2"),
        ("SUM(CAST({} AS REAL) * hours)", "3"),
        ("SUM(1 - {})", "2"),
        ("SUM({} + 0)", "2"),
    ],
)
def test_a_text_is_no_factor(ask: Ask, value: str, right: str) -> None:
    refused = ask(_TASKS, f"SELECT {value.format('done')} FROM data")

    assert "SQLite takes no text for true. Compare the text, as in done = 'TRUE'" in refused
    assert ask(_TASKS, f"SELECT {value.format('(done = ' + repr('TRUE') + ')')} FROM data") == right


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT COUNT(*) done FROM data", "4"),
        ("SELECT done, COUNT(*) FROM data GROUP BY done", "FALSE | 2 / TRUE | 2"),
        ("SELECT hours * 2 AS done FROM data WHERE id = 1", "4"),
        ("SELECT done || '-' || id FROM data WHERE id = 1", "TRUE-1"),
        ("SELECT id - 1, done FROM data WHERE id = 1", "0 | TRUE"),
        ("SELECT DISTINCT +done FROM data ORDER BY +done", "FALSE / TRUE"),
        ("SELECT CAST(done AS TEXT) FROM data WHERE id = 1", "TRUE"),
        ("SELECT 3 * (done = 'TRUE') FROM data WHERE id = 1", "3"),
    ],
)
def test_a_text_beside_a_calculation_is_no_factor(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_TASKS, sql) == rows


def test_a_text_under_a_new_name_is_no_factor(ask: Ask) -> None:
    inner = "SELECT SUM(h * d) FROM (SELECT hours AS h, {} AS d FROM data)"

    assert "SQLite takes no text for true" in ask(_TASKS, inner.format("done"))
    assert ask(_TASKS, inner.format("done = 'TRUE'")) == "3"
