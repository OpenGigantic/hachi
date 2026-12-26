"""BB-1032: a task that was done on the day it was due counted as late."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_TASKS = (
    "id,due,done\n1,2024-06-13,2024-06-13 00:00:00\n"
    "2,2024-06-13,2024-06-14 00:00:00\n3,2024-06-15,2024-06-14 00:00:00\n"
)
_LOGS = (
    "id,sent,seen\n1,2024-06-13 09:30,2024-06-13 09:30:00\n2,2024-06-13 09:30,2024-06-13 08:00:00\n"
)
_GERMAN = "id;due;done\n1;13.06.2024;13.06.2024 00:00\n2;13.06.2024;14.06.2024 00:00\n"


@pytest.mark.parametrize(
    ("table", "sql", "better", "rows"),
    [
        (_TASKS, "SELECT id FROM data WHERE done > due", "date(done) > date(due)", "2"),
        (_TASKS, "SELECT id FROM data WHERE done <= due", "date(done) <= date(due)", "1 / 3"),
        (_TASKS, "SELECT id FROM data WHERE done = due", "date(done) = date(due)", "1"),
        (
            _TASKS,
            "SELECT id FROM data WHERE done = '2024-06-14'",
            "date(done) = '2024-06-14'",
            "2 / 3",
        ),
        (
            _TASKS,
            "SELECT id FROM data WHERE done IN ('2024-06-13')",
            "date(done) IN ('2024-06-13')",
            "1",
        ),
        (_LOGS, "SELECT id FROM data WHERE seen = sent", "datetime(seen) = datetime(sent)", "1"),
        (
            _GERMAN,
            "SELECT id FROM data WHERE to_date(done) > to_date(due)",
            "date(to_date(done)) > date(to_date(due))",
            "2",
        ),
    ],
)
def test_a_day_is_the_same_as_its_first_moment(
    ask: Ask, table: str, sql: str, better: str, rows: str
) -> None:
    refused = ask(table, sql)

    assert "SQLite compares dates as texts" in refused
    assert "Use date(...) on both sides to compare days" in refused
    assert ask(table, f"{sql.partition('WHERE')[0]} WHERE {better}") == rows


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT id FROM data WHERE done >= '2024-06-14'", "2 / 3"),
        ("SELECT id FROM data WHERE done < '2024-06-14'", "1"),
        ("SELECT id FROM data WHERE date(done) = due", "1"),
        ("SELECT id FROM data WHERE done LIKE '2024-06-14%' ORDER BY done, id", "2 / 3"),
        ("SELECT COUNT(DISTINCT done) FROM data", "2"),
        ("SELECT id FROM data WHERE done = '2024-06-14 00:00:00'", "2 / 3"),
        ("SELECT julianday(done) - julianday(due) FROM data", "0 / 1 / -1"),
    ],
)
def test_what_is_right_with_letters_is_answered(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_TASKS, sql) == rows
