"""BB-1015: beside a column of times, 11.25 was always a quarter past eleven."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SHIFTS = (
    "Name,Von,Bis\nAnn,00.37,09.08\nBen,11.30,15.27\nCem,11.25,19.37\nDea,11.15,20.50\n"
    "Eva,08.50,12.00\n"
)
_QUESTION = "SELECT Name FROM data WHERE {}"


@pytest.mark.parametrize(
    ("condition", "time", "hours"),
    [
        ("Von = 11.25", ("Von = '11:25'", "Cem"), ("Von = '11:15'", "Dea")),
        (
            "Von <= 11.25",
            ("Von <= '11:25'", "Ann / Cem / Dea / Eva"),
            ("Von <= '11:15'", "Ann / Dea / Eva"),
        ),
        ("Von = 08.50", ("Von = '08:50'", "Eva"), ("Von = '08:30'", "")),
    ],
)
def test_a_number_that_can_be_a_time_is_asked_about(
    ask: Ask, condition: str, time: tuple[str, str], hours: tuple[str, str]
) -> None:
    refused = ask(_SHIFTS, _QUESTION.format(condition))

    written = condition.split()[-1]
    as_time, as_hours = (sql.split()[-1] for sql, _ in (time, hours))
    assert f"Write {as_time} for the time, or {as_hours} for {written} hours." in refused
    for sql, names in (time, hours):
        if names:
            assert ask(_SHIFTS, _QUESTION.format(sql)) == names


@pytest.mark.parametrize(
    ("condition", "names"),
    [
        ("to_number(Von) <= 11.25", "Ann / Dea / Eva"),
        ("Von < 8.5", "Ann"),
        ("Von >= 11.00", "Ben / Cem / Dea"),
        ("Von > 09.50", "Ben / Cem / Dea"),
    ],
)
def test_a_number_with_one_meaning_is_answered(ask: Ask, condition: str, names: str) -> None:
    assert ask(_SHIFTS, _QUESTION.format(condition)) == names
