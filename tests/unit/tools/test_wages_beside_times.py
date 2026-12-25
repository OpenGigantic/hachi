"""BB-1027: a wage of 12.50 was taken for the time ``12.30 Uhr``, which is as many hours."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SHIFTS = (
    "Name,Beginn,Ende,Lohn\nAnna,12.30 Uhr,18.15 Uhr,12.00\nBen,8.00 Uhr,16.45 Uhr,12.50\n"
    "Cem,7.30 Uhr,15.15 Uhr,13.25\nDora,9.00 Uhr,17.30 Uhr,12.41\n"
)
_HOURS = "to_number(Ende) - to_number(Beginn)"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (f"SELECT SUM(CASE WHEN Lohn < 12.41 THEN {_HOURS} END) FROM data", "5.75"),
        (
            f'SELECT Name, {_HOURS} FROM data AS d WHERE d."Lohn" <= 12.45 ORDER BY Name',
            "Anna | 5.75 / Dora | 8.5",
        ),
        ("SELECT Name FROM data WHERE Lohn > 12.41 AND to_number(Ende) > 16", "Ben"),
    ],
)
def test_a_wage_is_no_time(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_SHIFTS, sql) == rows


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT Name FROM data WHERE to_number(Beginn) < 12.41",
        "WITH t AS (SELECT Name, to_number(Beginn) AS b FROM data) "
        "SELECT Name FROM t WHERE b < 12.41",
        # Here, this name is no wage.
        "SELECT Name FROM (SELECT Name, to_number(Beginn) AS Lohn FROM data) WHERE Lohn < 12.41",
    ],
)
def test_a_time_beside_wages_is_still_one(ask: Ask, sql: str) -> None:
    assert "to_number gives hours for the times in Beginn" in ask(_SHIFTS, sql)


@pytest.mark.parametrize("wage", ["Lohn", "to_number(Lohn)"])
def test_a_wage_under_a_new_name_is_no_time(ask: Ask, wage: str) -> None:
    """BB-1047: the advice for 11.30 was to write 11.5, which leaves out a wage of 11.50."""
    table = _SHIFTS.replace("12.30 Uhr", "11.30 Uhr").replace("13.25", "11.50")
    sql = (
        f"WITH t AS (SELECT Name, to_number(Beginn) AS s, {wage} AS rate FROM data) "
        "SELECT Name FROM t WHERE {}"
    )

    assert ask(table, sql.format("s < 12 AND rate > 11.30")) == "Anna / Ben / Cem / Dora"
    assert "Write 11.5" in ask(table, sql.format("s <= 11.30 AND rate > 11"))
