"""BB-1053: advice about dates and times that led to the next refusal, or to no rows."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_BREAKS = "Name,Start,Break\nAnna,8:15,0:45\nBen,9:00,60\nCem,7:30,1:30\nDora,7:45,90\n"
_ROSTER = (
    "Name,Datum,Beginn,Ende\nAnna,2026-02-02,8.15,16.30\nBen,2026-02-03,9.30,17.15\n"
    "Anna,2026-02-09,7.45,15.30\nBen,2026-02-10,8.00,16.45\n"
)
_TRAINS = "Tag,Start,Zug\n03.02.2026,08:15,A\n04.02.2026,09:05,B\n14.02.2026,10:20,A\n"
_ROOMS = "Datum,Dauer,Beginn\n2026-02-03,45,8:15\n2026-02-04,90,9:30\n2026-02-05,60,10:00\n"


def test_a_time_in_quotes_gets_its_number(ask: Ask) -> None:
    sql = "SELECT Name FROM data WHERE to_number(Break, 'h:mm', 'min') > {} ORDER BY Name"

    assert "which is 0.75 for '0:45'" in ask(_BREAKS, sql.format("'0:45'"))
    assert ask(_BREAKS, sql.format("0.75")) == "Ben / Cem / Dora"


def test_the_day_of_the_week_stays_in_the_question(ask: Ask) -> None:
    """The advice was to leave out strftime(...), which reads the dates and not the times."""
    sql = "SELECT strftime('%w', Datum) AS d, SUM({}(Ende{}) - {}(Beginn{})) FROM data GROUP BY d"

    refused = ask(_ROSTER, sql.format("to_number", "", "to_number", ""))

    assert "Use to_number(Beginn, 'h:mm') for the hours" in refused
    assert "Leave out" not in refused
    hours = ask(_ROSTER, sql.format("to_number", ", 'h:mm'", "to_number", ", 'h:mm'"))
    assert hours == "1 | 16 / 2 | 16.5"


@pytest.mark.parametrize(
    ("table", "sql", "advice"),
    [
        (_TRAINS, "SELECT datetime(Tag || ' ' || Start) FROM data", "Use to_date(Tag)"),
        (
            _ROOMS,
            "SELECT datetime(Datum || ' ' || Beginn, Dauer || ' minutes') FROM data",
            "julianday(to_date(Datum)) + to_number(Beginn) / 24.0 for a day with its time",
        ),
    ],
)
def test_a_day_and_a_time_in_one_text(ask: Ask, table: str, sql: str, advice: str) -> None:
    """The advice named the length of a meeting in place of its time."""
    assert advice in ask(table, sql)


def test_the_joined_text_works_with_the_day_from_to_date(ask: Ask) -> None:
    sql = "SELECT datetime(to_date(Tag) || ' ' || Start) FROM data LIMIT 1"

    assert ask(_TRAINS, sql) == "2026-02-03 08:15:00"
