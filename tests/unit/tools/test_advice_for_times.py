"""BB-1014: the advice for a time was a number that counted as another time."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SHIFTS = "Name,From,To\nAnn,08.37,15.15\nBen,10.09,15.03\nCem,10.15,20.01\nDea,11.27,16.30\n"


@pytest.mark.parametrize(
    ("condition", "better", "names"),
    [
        ('"From" <= 10.09', "\"From\" <= to_number('10:09', 'h:mm')", "Ann / Ben"),
        ('"From" = 11.27', "\"From\" = to_number('11:27', 'h:mm')", "Dea"),
        (
            "to_number(\"From\") <= '10:09'",
            "to_number(\"From\") <= to_number('10:09')",
            "Ann / Ben",
        ),
        ('to_number("To") = 15.03', "to_number(\"To\") = to_number('15:03', 'h:mm')", "Ben"),
    ],
)
def test_the_advice_for_a_time_is_no_other_time(
    ask: Ask, condition: str, better: str, names: str
) -> None:
    question = "SELECT Name FROM data WHERE {}"

    assert f"Write {better[better.rindex('to_number') :]}" in ask(
        _SHIFTS, question.format(condition)
    )
    assert ask(_SHIFTS, question.format(better)) == names


def test_other_numbers_of_hours_are_short(ask: Ask) -> None:
    refused = ask(_SHIFTS, 'SELECT Name FROM data WHERE "From" <= 10.12')

    assert "Write 10.2, or '10:12' beside the column." in refused
    assert ask(_SHIFTS, 'SELECT Name FROM data WHERE "From" <= 10.2') == "Ann / Ben"
