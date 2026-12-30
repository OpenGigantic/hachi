"""Columns whose amounts are written in several ways, so that they go by letters."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_PERCENT = "name;percent\nOmar;78%\nSara;64,5%\nAli;90 %\nMaha;n/a\nReem;92.5%\nHind;-\nZaid;47%\n"
_WEIGHT = "day;kg\n1;62,5 kg\n2;62,1\n3;61.0 kg\n4;61,0\n5;60.8\n6;61\n"
_RUNS = "id;time\n1;1:02:45\n2;59:12\n3;48:30\n4;2:10:05\n"


@pytest.mark.parametrize(
    ("table", "sql", "advice"),
    [
        (_PERCENT, "SELECT COUNT(*) FROM data WHERE percent >= 80", "to_number(percent)"),
        (_PERCENT, "SELECT COUNT(*) FROM data WHERE percent < 50", "to_number(percent)"),
        (_PERCENT, "SELECT name FROM data ORDER BY percent DESC LIMIT 1", "to_number(percent)"),
        (_WEIGHT, "SELECT COUNT(*) FROM data WHERE kg > 61", "to_number(kg)"),
        (_RUNS, "SELECT id FROM data ORDER BY time DESC LIMIT 1", "to_number(time"),
    ],
)
def test_two_signs_before_decimals_are_no_reason_to_go_by_letters(
    ask: Ask, table: str, sql: str, advice: str
) -> None:
    """BB-938: an n/a was "above 80%", because nothing checked such a column."""
    refused = ask(table, sql)

    assert refused.startswith("Error: ")
    assert "letter by letter" in refused
    assert f"Use {advice}" in refused


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_PERCENT, "SELECT COUNT(*) FROM data WHERE to_number(percent) >= 80", "2"),
        (_PERCENT, "SELECT name FROM data ORDER BY to_number(percent) DESC LIMIT 1", "Reem"),
        (_PERCENT, "SELECT name FROM data WHERE percent = '64,5%'", "Sara"),
        (_PERCENT, "SELECT COUNT(percent) FROM data", "7"),
        (_WEIGHT, "SELECT COUNT(*) FROM data WHERE to_number(kg) > 61", "2"),
        (_WEIGHT, "SELECT kg FROM data WHERE day = 3", "61.0 kg"),
    ],
)
def test_other_questions_about_them_are_answered(ask: Ask, table: str, sql: str, rows: str) -> None:
    assert ask(table, sql) == rows
