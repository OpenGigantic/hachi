"""BB-911: times such as 59:12, which can be hours or minutes."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_RUNS = "id,took\n1,59:12\n2,1:02:45\n3,45:30\n4,1:05:00\n"
_SHEET = "day,took\n1,1:30\n2,0:45\n3,10:00\n"
_FULL = "day,took\n1,1:30:00\n2,0:45:30\n3,10:00:00\n"
_FORMS = (
    "Use to_number(took, 'h:mm') to get hours if '59:12' begins with hours, or "
    "to_number(took, 'm:ss') to get minutes if it begins with minutes"
)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT MAX(took) FROM data",
        "SELECT id FROM data ORDER BY took DESC LIMIT 1",
        "SELECT id FROM data WHERE took > '10:00'",
        "SELECT SUM(took) FROM data",
        "SELECT a.id FROM data a JOIN data b ON a.took < b.took AND b.id = 1",
        "SELECT SUM(split_part(took, ':', 1) * 60 + split_part(took, ':', 2)) FROM data",
    ],
)
def test_nobody_knows_whether_59_12_is_longer_than_1_02_45(ask: Ask, sql: str) -> None:
    """The longest run was the one with 59:12."""
    assert _FORMS in ask(_RUNS, sql).replace("a.took", "took")


@pytest.mark.parametrize(
    ("sql", "answer"),
    [
        ("SELECT id FROM data ORDER BY to_number(took, 'm:ss') DESC", "4 / 2 / 1 / 3"),
        ("SELECT MAX(to_number(took, 'm:ss')) FROM data", "65"),
        ("SELECT MAX(to_number(took, 'h:mm')) FROM data", "59.2"),
        ("SELECT id FROM data WHERE to_number(took, 'm:ss') < 60 ORDER BY id", "1 / 3"),
        ("SELECT id FROM data WHERE took = '59:12'", "1"),
        ("SELECT id FROM data WHERE took IN ('59:12', '1:05:00') ORDER BY id", "1 / 4"),
        ("SELECT COUNT(DISTINCT took) FROM data", "4"),
        (
            "SELECT SUM(CASE WHEN took LIKE '%:%:%' THEN split_part(took, ':', 1) * 3600 + "
            "split_part(took, ':', 2) * 60 + split_part(took, ':', 3) ELSE "
            "split_part(took, ':', 1) * 60 + split_part(took, ':', 2) END) FROM data",
            "13947",
        ),
    ],
)
def test_a_question_that_says_it_is_answered(ask: Ask, sql: str, answer: str) -> None:
    assert ask(_RUNS, sql) == answer


@pytest.mark.parametrize("unit", ["h", "min", "kg"])
def test_a_time_without_a_unit_is_not_converted(ask: Ask, unit: str) -> None:
    """``to_number(took, 'min')`` gave 12.25, which are hours."""
    refused = ask(_SHEET, f"SELECT SUM(to_number(took, '{unit}')) FROM data")

    assert "'1:30' has no unit. Use to_number(..., 'h:mm') to get hours" in refused


@pytest.mark.parametrize(
    ("sql", "answer"),
    [
        ("SELECT SUM(to_number(took, 'min')) FROM data", "735.5"),
        ("SELECT SUM(to_number(took, 'm:ss')) FROM data", "735.5"),
        ("SELECT day FROM data WHERE to_number(took, 'min') > 60 ORDER BY day", "1 / 3"),
    ],
)
def test_a_time_with_seconds_begins_with_hours(ask: Ask, sql: str, answer: str) -> None:
    assert ask(_FULL, sql) == answer


def test_a_ratio_is_no_time(ask: Ask) -> None:
    """One ``16:2`` tells that 8:25 is no time either."""
    ratios = ["8:25", "16:2", "23:25", "38:38", "5:24", "22:31", "24:17", "2:35", "40:31", "21:38"]

    answer = ask("\n".join(["mix", *ratios, "14:29", ""]), "SELECT MIN(mix), MAX(mix) FROM data")

    assert answer == "14:29 | 8:25"


def test_a_time_is_found_beside_another_text(ask: Ask) -> None:
    """The number for 2:32 has more digits than its copy in the check had (BB-909)."""
    table = "id,start\n1,9:39\n2,2:32\n3,12:18\n"

    assert ask(table, "SELECT id FROM data WHERE start IN ('2:32', 'x')") == "2"
