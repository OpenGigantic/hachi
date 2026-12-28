"""BB-1000: ORDER BY to_number(Start) was refused because another column has minutes."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SHIFTS = (
    "Date,Worker,Start,End,Break\n02/03/2026,Hemi,6:30am,2:30pm,30 min\n"
    "03/03/2026,Kate,1:00pm,9:00pm,45m\n04/03/2026,Liam,6:00am,2:00pm,1 hr\n"
    "07/03/2026,Sione,2:00pm,open,30 min\n"
)
_JOBS = "job,planned,extra\nRoof,2.5 h,1 h\nDoor,3 h,30 min\nWall,10 h,45 min\n"
_BOXES = "box,full,empty\nA,2 kg,1 kg\nB,3 kg,500 g\nC,10 kg,750 g\n"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (
            "SELECT Worker, Date, Start, to_number(Start) AS start_h FROM data "
            "ORDER BY to_number(Start) DESC LIMIT 3",
            "Sione | 07/03/2026 | 2:00pm | 14 / Kate | 03/03/2026 | 1:00pm | 13 "
            "/ Hemi | 02/03/2026 | 6:30am | 6.5",
        ),
        ("SELECT Worker, to_number(Start) AS h FROM data ORDER BY h LIMIT 1", "Liam | 6"),
        ("SELECT MIN(to_number(Start)), MAX(to_number(Start)) FROM data", "6 | 14"),
        ("SELECT ROUND(AVG(to_number(Start)), 2) FROM data", "9.88"),
        ("SELECT Worker FROM data WHERE to_number(Start) > 7 ORDER BY Worker", "Kate / Sione"),
        (
            "SELECT CASE WHEN to_number(Start) < 12 THEN 'am' ELSE 'pm' END AS part, COUNT(*) "
            "FROM data GROUP BY part ORDER BY part",
            "am | 2 / pm | 2",
        ),
    ],
)
def test_the_hours_of_a_time_stay_hours(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_SHIFTS, sql) == rows


@pytest.mark.parametrize(
    ("table", "column", "rows"),
    [(_JOBS, "planned", "10 / 3 / 2.5"), (_BOXES, "full", "10 / 3 / 2")],
)
def test_one_unit_beside_a_column_with_two(ask: Ask, table: str, column: str, rows: str) -> None:
    sql = f"SELECT to_number({column}) AS n FROM data ORDER BY n DESC"

    assert ask(table, sql) == rows


def test_a_lost_order_is_still_found(ask: Ask) -> None:
    lost = "SELECT job FROM (SELECT job, TRIM(planned) AS p, to_number(planned) AS n FROM data) "

    assert "letter by letter" in ask(_JOBS, lost + "ORDER BY p DESC LIMIT 1")
    assert ask(_JOBS, lost + "ORDER BY n DESC LIMIT 1") == "Wall"


def test_a_column_with_two_units_is_compared_in_one(ask: Ask) -> None:
    """BB-1055: beside grams and kilograms without a function, the check stays strict."""
    boxes = "box,full,empty\nA,2 kg,1 kg\nB,1 kg,500 g\nC,10 kg,1000 g\nD,0.5 kg,60 g\n"
    sql = "SELECT box, to_number(full) AS n FROM data WHERE {} ORDER BY n"

    assert "to_number(empty, 'g')" in ask(boxes, sql.format("empty < full"))
    better = sql.format("to_number(empty, 'g') < to_number(full, 'g')")
    assert ask(boxes, better) == "D | 0.5 / B | 1 / A | 2 / C | 10"
