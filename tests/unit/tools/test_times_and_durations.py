"""BB-909: times such as 9:30 and 2:15 PM, and durations such as 1:30 and 1h 30min."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from hachi.tools._parts_of_amounts import read_whole

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_VISITS = "name,start\nAnn,10:15\nBo,9:30\nCy,14:00\nDi,8:05\n"
_IN_HALVES = "name,start\nAnn,10:15 AM\nBo,9:30 AM\nCy,2:00 PM\nDi,12:05 AM\n"
_SHEET = "day,hours\n1,1:30\n2,0:45\n3,10:00\n"  # 12:15
_JOBS = "job,took\na,1h 30min\nb,45min\nc,2h\nd,10h 5min\n"  # 14h 20min


@pytest.mark.parametrize(
    ("cell", "number", "unit"),
    [
        ("9:30", 9.5, ""),
        ("09:30", 9.5, ""),
        ("1:30:36", 1.51, ""),
        ("120:15", 120.25, ""),
        ("-1:30", -1.5, ""),
        ("12:15 AM", 0.25, ""),
        ("12:15 PM", 12.25, ""),
        ("2:30 p.m.", 14.5, ""),
        ("1h 30min", 1.5, "h"),
        ("1h30m", 1.5, "h"),
        ("1 hour, 15 minutes", 1.25, "h"),
        ("2 days 12 hours", 2.5, "days"),
        ("1 min 30 s", 1.5, "min"),
        ("2 kg 500 g", 2.5, "kg"),
        ("3 m 20 cm", 3.2, "m"),
    ],
)
def test_an_amount_with_several_parts_is_one_number(cell: str, number: float, unit: str) -> None:
    whole = read_whole(cell)

    assert whole is not None
    assert whole.number == pytest.approx(number)
    assert (whole.unit.name if whole.unit else "") == unit


@pytest.mark.parametrize(
    "cell",
    ["16:9", "2:1", "9:75", "13:15 PM", "0:15 AM", "1:2:3", "30min 1h", "2 kg 3 h", "1h", "12 Main"]
    + ["2026-01-02 09:30", "10:00-11:00", "1h 2h", "5 people 3 pages", ""],
)
def test_a_ratio_a_range_and_a_wrong_order_are_no_such_amount(cell: str) -> None:
    assert read_whole(cell) is None


@pytest.mark.parametrize(
    ("table", "sql", "answer"),
    [
        (_VISITS, "SELECT name FROM data ORDER BY start LIMIT 1", "Di"),
        (_VISITS, "SELECT MIN(start), MAX(start) FROM data", "8:05 | 14:00"),
        (_VISITS, "SELECT name FROM data WHERE start >= '10:00' ORDER BY start", "Ann / Cy"),
        (_VISITS, "SELECT name FROM data WHERE start < 10 ORDER BY start", "Di / Bo"),
        (_VISITS, "SELECT name FROM data WHERE start = '09:30'", "Bo"),
        (_IN_HALVES, "SELECT name FROM data ORDER BY start", "Di / Bo / Ann / Cy"),
        (_IN_HALVES, "SELECT name FROM data WHERE start > '12:00'", "Cy"),
        (_SHEET, "SELECT day FROM data ORDER BY hours DESC LIMIT 1", "3"),
        (_SHEET, "SELECT SUM(to_number(hours)) FROM data", "12.25"),
        (
            _SHEET,
            "SELECT SUM(split_part(hours, ':', 1) * 60 + split_part(hours, ':', 2)) FROM data",
            "735",
        ),
        (_JOBS, "SELECT job FROM data ORDER BY took DESC LIMIT 1", "d"),
        (_JOBS, "SELECT job FROM data WHERE took > '80 min' ORDER BY took", "a / c / d"),
        (_JOBS, "SELECT SUM(to_number(took, 'min')) FROM data", "860"),
    ],
)
def test_times_go_by_their_value(ask: Ask, table: str, sql: str, answer: str) -> None:
    """The last visit was the one at 9:30, because a 9 is above a 1."""
    assert ask(table, sql) == answer


@pytest.mark.parametrize(
    ("table", "sql", "advice"),
    [
        (_SHEET, "SELECT SUM(hours) FROM data", "to_number(hours), which is 1.5 for '1:30'"),
        (_SHEET, "SELECT AVG(hours) FROM data", "to_number(hours), which is 1.5 for '1:30'"),
        (_JOBS, "SELECT SUM(took) FROM data", "to_number(took, 'h'), which converts all of them"),
        (_JOBS, "SELECT SUM(to_number(took)) FROM data", "to_number(took, 'h')"),
    ],
)
def test_the_first_number_of_a_time_is_not_its_sum(
    ask: Ask, table: str, sql: str, advice: str
) -> None:
    """``SUM(hours)`` gave 11 for 1:30, 0:45, and 10:00."""
    assert f"Use {advice}" in ask(table, sql)


def test_a_limit_can_have_another_unit_than_the_highest_time_of_a_group(ask: Ask) -> None:
    """MAX(...) has no order of its own, so the question also runs on the numbers."""
    table = "team,took\nx,9h 20min\nx,30h 5min\ny,1h 10min\nz,10h\n"
    sql = "SELECT team FROM data GROUP BY team HAVING MAX({}) > {} ORDER BY team"

    refused = ask(table, sql.format("took", "'90 min'"))

    assert "Use to_number(took), which is 9.33333333333333 for '9h 20min'" in refused
    assert ask(table, sql.format("to_number(took)", "1.5")) == "x / z"
