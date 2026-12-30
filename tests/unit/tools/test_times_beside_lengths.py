"""BB-1051 and BB-1052: 8:15 AM beside a break of 45 min, and 1.25 h asked for as h:mm."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SHIFTS = (
    "Name,Team,Start,End,Break\nAnna,A,8:15 AM,4:30 PM,45 min\nBen,B,10:30 AM,6:15 PM,1 h 15 min\n"
    "Cem,A,10:45 AM,3:30 PM,30 min\nDora,B,11:00 AM,7:00 PM,1 h\n"
)
_FILMS = (
    "Film,Showtime,Length\nAlien,8:15 PM,117 min\nHeat,7:00 PM,2 h 50 min\nUp,3:30 PM,1 h 36 min\n"
)


def _write(cells: str) -> str:
    return "Task,Dauer\n" + "".join(f"{n},{cell}\n" for n, cell in enumerate(cells.split("|")))


def test_a_time_of_day_is_found_beside_breaks(ask: Ask) -> None:
    early = "SELECT Film FROM data WHERE Showtime > '18:00' AND to_number(Length, 'h') < 2"

    assert ask(_SHIFTS, "SELECT Name FROM data WHERE Start < '09:00'") == "Anna"
    assert ask(_FILMS, early) == "Alien"


@pytest.mark.parametrize(
    ("condition", "better", "team"),
    [
        ("MIN(Start) < '09:00'", "MIN(to_number(Start)) < 9", "A"),
        ("MAX(End) > '18:30'", "MAX(to_number(End)) > 18.5", "B"),
    ],
)
def test_the_earliest_time_of_a_team_is_asked_for(
    ask: Ask, condition: str, better: str, team: str
) -> None:
    """The answer was the other team, because 10:30 AM is below 8:15 AM as a text."""
    sql = "SELECT Team FROM data GROUP BY Team HAVING {}"

    assert "Use to_number(" in ask(_SHIFTS, sql.format(condition))
    assert ask(_SHIFTS, sql.format(better)) == team


@pytest.mark.parametrize(
    ("cells", "hours"),
    [
        ("1.25 h|0.75 h|2.5 h", "4.5"),
        ("5.5 h|80 min|0.5 h|3.25 h", "10.583"),
        ("0.25 h|9.75 h|65 min", "11.083"),
        ("7.30 h|8.00 h|6.45 h", "22.25"),
    ],
)
def test_decimal_hours_are_no_minutes(ask: Ask, cells: str, hours: str) -> None:
    """Beside 0.75 h, 1.25 h was read as 1:25. Alone, 7.30 h is half past seven."""
    sql = "SELECT ROUND(SUM(to_number(Dauer, 'h:mm')), 3) FROM data"

    assert ask(_write(cells), sql) == hours


def test_hours_that_can_be_both_are_named(ask: Ask) -> None:
    answer = ask(_write("1.30 h|45 min|2.15 h"), "SELECT to_number(Dauer, 'h:mm') FROM data")

    assert "found no number in '1.30 h', '2.15 h'" in answer
