"""BB-1055: one number in two columns switched the second answer off."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_TASKS = (
    "Task,Team,Planned,Actual,Overtime,Cost\nSetup,Red,45 min,120 min,2 h,$20.00\n"
    "Wiring,Red,30 min,95 min,1 h,$45.00\nPaint,Blue,2 h,125 min,0.5 h,$150.00\n"
    "Test,Blue,1.5 h,40 min,3 h,$9.00\n"
)


@pytest.mark.parametrize(
    ("sql", "better", "rows"),
    [
        (
            "SELECT Team, SUM(to_number(Planned)) AS planned, SUM(to_number(Actual)) AS actual "
            "FROM data GROUP BY Team",
            "SELECT Team, SUM(to_number(Planned, 'min')), SUM(to_number(Actual)) FROM data "
            "GROUP BY Team ORDER BY Team",
            "Blue | 210 | 165 / Red | 75 | 215",
        ),
        (
            "SELECT Team, SUM(to_number(Actual)), SUM(to_number(Overtime)) FROM data "
            "GROUP BY Team HAVING MAX(Cost) > '$50'",
            "SELECT Team, SUM(to_number(Actual)), SUM(to_number(Overtime)) FROM data "
            "GROUP BY Team HAVING MAX(to_number(Cost)) > 50",
            "Blue | 165 | 3.5",
        ),
        (
            "SELECT Team, SUM(to_number(Planned)) AS total, SUM(to_number(Actual)) FROM data "
            "WHERE Planned > '10 min' GROUP BY Team",
            "SELECT Team, SUM(to_number(Planned, 'min')), SUM(to_number(Actual)) FROM data "
            "WHERE to_number(Planned, 'min') > 10 GROUP BY Team ORDER BY Team",
            "Blue | 210 | 165 / Red | 75 | 215",
        ),
        (
            "SELECT Task, to_number(Actual) FROM data WHERE COALESCE(Planned, '0 min') > '40 min'",
            "SELECT Task, to_number(Actual) FROM data WHERE to_number(Planned, 'min') > 40 "
            "ORDER BY Task",
            "Paint | 125 / Setup | 120 / Test | 40",
        ),
    ],
)
def test_hours_beside_minutes_are_found(ask: Ask, sql: str, better: str, rows: str) -> None:
    """Blue had 3.5, which are hours, beside the 75 minutes of Red."""
    assert "Use to_number(" in ask(_TASKS, sql)
    assert ask(_TASKS, better) == rows
