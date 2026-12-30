"""BB-1024: a dash among times such as ``1:30`` and ``45 min`` was a value."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_EFFORT = (
    "Task,Team,Effort\nLogin,A,1:30\nSearch,B,45 min\nExport,A,-\nMail,B,2:15\nDocs,A,n/a\n"
    "Tests,B,90 min\n"
)
_HOURS = "to_number(Effort, 'h:mm')"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT Task FROM data WHERE Effort IS NULL", "Export / Docs"),
        ("SELECT COUNT(Effort) FROM data", "4"),
        ("SELECT COUNT(*) FROM data WHERE Effort IS NOT NULL", "4"),
        ("SELECT COALESCE(Effort, 'open') FROM data WHERE Team = 'A'", "1:30 / open / open"),
        (f"SELECT SUM({_HOURS}) / COUNT(Effort) FROM data", "1.5"),
        (
            f"SELECT Task FROM data WHERE Effort IS NOT NULL ORDER BY {_HOURS} DESC, Task",
            "Mail / Login / Tests / Search",
        ),
    ],
)
def test_a_dash_among_times_is_no_value(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_EFFORT, sql) == rows


def test_a_question_for_the_dash_is_told_how_to_ask(ask: Ask) -> None:
    refused = ask(_EFFORT, "SELECT Task FROM data WHERE Effort = '-'")

    assert "The cells of Effort with '-' are empty here. Use Effort IS NULL." in refused


def test_a_dash_among_names_stays(ask: Ask) -> None:
    table = "Task,Room\nLogin,1:30\nSearch,Hall\nExport,-\nMail,Yard\nDocs,Attic\n"

    assert ask(table, "SELECT Task FROM data WHERE Room = '-'") == "Export"
