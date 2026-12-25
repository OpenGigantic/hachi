"""BB-1025: a question wrote 11.30 beside 11:30, and SQLite took it for 11.3 hours."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from hachi.tools._table_questions import Source
from hachi.tools._table_questions import ask as answer_question

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_COLONS = (
    "Name,Start,Pay\nAnna,7:30,12.50\nBen,8:00,11.30\nCem,11:30,14.00\nDora,9:15,12.50\n"
    "Eli,12:45,11.30\n"
)
_BOTH = "Name,Von,Rate\nA,8:30,15.98\nB,7.25,27.98\nC,6:50,21.29\nD,6:20,19.38\n"
_BOTH_AT_ONE_TIME = "Name,Departure\nA,5.30\nB,5:45\nC,8:15\nD,5.45\nE,9:00\n"
_POINTS = "Bus,Start\nA,06.08\nB,06.42\nC,08.15\nD,18.15\nE,16.28\n"


@pytest.mark.parametrize(
    ("table", "condition", "advice", "better", "rows"),
    [
        (
            _COLONS,
            "Start <= '11.30'",
            "Write '11:30' there",
            "Start <= '11:30'",
            "Anna / Ben / Cem / Dora",
        ),
        (
            _COLONS,
            "Start <= 11.30",
            "Write 11.5, or '11:30' beside the column",
            "Start <= 11.5",
            "Anna / Ben / Cem / Dora",
        ),
        (
            _COLONS,
            "to_number(Start) > 11.30",
            "Write 11.5.",
            "to_number(Start) > 11.5",
            "Eli",
        ),
        (
            _BOTH,
            "Von <= '06.20'",
            "Use to_number(Von, 'h:mm') there, and compare it with to_number('6:20', 'h:mm')",
            "to_number(Von, 'h:mm') <= to_number('6:20', 'h:mm')",
            "D",
        ),
        (
            _BOTH_AT_ONE_TIME,
            "Departure = '5:45'",
            "Some times in Departure have a point, and others a colon",
            "to_number(Departure, 'h:mm') = to_number('5:45', 'h:mm')",
            "B / D",
        ),
        (
            _POINTS.replace("Bus", "Name"),
            "to_number(Start) < 8.25",
            "compare it with to_number('8:25', 'h:mm') for the time, or with 8.25 for the hours",
            "to_number(Start, 'h:mm') < 8.25",
            "A / B",
        ),
        (
            _POINTS.replace("Bus", "Name"),
            "to_number(Start) < 8.25",
            "8.25 can be 8:25 or a number of hours",
            "to_number(Start, 'h:mm') < to_number('8:25', 'h:mm')",
            "A / B / C",
        ),
    ],
)
def test_a_time_with_a_point_is_asked_about(  # noqa: PLR0913, PLR0917 (one table of cases)
    ask: Ask, table: str, condition: str, advice: str, better: str, rows: str
) -> None:
    question = "SELECT Name FROM data WHERE {}"

    assert advice in ask(table, question.format(condition))
    assert ask(table, question.format(better)) == rows


@pytest.mark.parametrize(
    ("table", "condition", "rows"),
    [
        (_COLONS, "Pay = 11.30", "Ben / Eli"),
        (_COLONS, "Pay > 11.30 AND Start < '9:00'", "Anna"),
        (_COLONS, "Pay > '11.30'", "Anna / Cem / Dora"),
        (_COLONS, "to_number(Start) < 8.25", "Anna / Ben"),
        (_COLONS, "Start <= '10.00'", "Anna / Ben / Dora"),
        (_BOTH, "Rate > 21.29", "B"),
        (_POINTS.replace("Bus", "Name"), "to_number(Start) < 8.10", "A / B"),
        (_POINTS.replace("Bus", "Name"), "to_number(Start) < 10.25", "A / B / C"),
        ("Name,Hours\nA,1:30\nB,2:15\nC,0:45\n", "to_number(Hours) > 1.25", "A / B"),
    ],
)
def test_other_numbers_beside_times_are_answered(
    ask: Ask, table: str, condition: str, rows: str
) -> None:
    assert ask(table, f"SELECT Name FROM data WHERE {condition}") == rows


@pytest.mark.parametrize(
    ("table", "described"),
    [
        (_POINTS, "to_number(Start, 'h:mm'), which is 6.13333 hours for '06.08' if this is"),
        (_COLONS, "to_number(Start), which is 7.5 for '7:30'"),
        (_POINTS.replace("Start", "Price"), "to_number(Price), which is 6.08 for '06.08'"),
        (
            "Name,Beginn\nA,7.30 h\nB,8.00 h\nC,6.45 h\nD,9.15 h\n",
            "to_number(Beginn, 'h:mm'), which is 7.5 hours for '7.30 h' if this is a time of day",
        ),
    ],
)
def test_the_description_names_the_form_for_hours(table: str, described: str) -> None:
    """BB-1026: it named the form that the same tool refuses."""
    answer = answer_question(Source(table, "csv", ("data",)), "SELECT COUNT(*) FROM data")

    assert described in answer
