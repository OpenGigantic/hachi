"""BB-1013: one group had its sum in hours and another one in minutes, without a word."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_GYM = "Exercise,Duration\nSquat,25 min\nSquat,28 min\nRow,30 min\nRun,1 h 15 min\nRow,\nBike,2 h\n"
_GOODS = "item,weight\nTea,500 g\nTea,250 g\nRice,2 kg\nRice,5 kg\nSalt,1 kg\n"


@pytest.mark.parametrize(
    ("sql", "better", "rows"),
    [
        (
            "SELECT Exercise, SUM(to_number(Duration)) AS m FROM data GROUP BY Exercise "
            "ORDER BY m DESC",
            "'min'",
            "Bike | 120 / Run | 75 / Squat | 53 / Row | 30",
        ),
        (
            "SELECT Exercise, MAX(to_number(Duration)) FROM data WHERE Duration IS NOT NULL "
            "AND Duration <> '' GROUP BY Exercise ORDER BY Exercise",
            "'min'",
            "Bike | 120 / Row | 30 / Run | 75 / Squat | 28",
        ),
        (
            "SELECT DISTINCT Exercise, AVG(to_number(Duration)) OVER (PARTITION BY Exercise) "
            "FROM data ORDER BY Exercise",
            "'min'",
            "Bike | 120 / Row | 30 / Run | 75 / Squat | 26.5",
        ),
        (
            "SELECT Exercise, COUNT(Duration), SUM(to_number(d.Duration)) FROM data d "
            "GROUP BY Exercise ORDER BY Exercise LIMIT 2",
            "'min'",
            "Bike | 1 | 120 / Row | 1 | 30",
        ),
    ],
)
def test_groups_with_their_own_units_are_converted(
    ask: Ask, sql: str, better: str, rows: str
) -> None:
    assert "Use to_number(Duration, 'min'), which converts all of them." in ask(_GYM, sql)
    assert ask(_GYM, sql.replace("Duration))", f"Duration, {better}))")) == rows


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (
            "SELECT CASE WHEN weight LIKE '%kg' THEN 'kg' ELSE 'g' END AS u, "
            "SUM(to_number(weight)) FROM data GROUP BY u",
            "g | 750 / kg | 8",
        ),
        (
            "SELECT TRIM(weight, '0123456789 ') AS u, SUM(to_number(weight)) FROM data GROUP BY u",
            "g | 750 / kg | 8",
        ),
        (
            "SELECT item, unit_of(weight), SUM(to_number(weight)) FROM data GROUP BY item "
            "ORDER BY item",
            "Rice | kg | 7 / Salt | kg | 1 / Tea | g | 750",
        ),
        (
            "SELECT item, SUM(to_number(weight) * CASE WHEN weight LIKE '%kg' THEN 1000 ELSE 1 "
            "END) FROM data GROUP BY item ORDER BY item",
            "Rice | 7000 / Salt | 1000 / Tea | 750",
        ),
    ],
)
def test_groups_with_a_unit_that_shows_are_left_alone(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_GOODS, sql) == rows


def test_groups_in_one_unit_are_converted_with_the_others(ask: Ask) -> None:
    """The unit isn't in the answer, so 7 could be grams just as well."""
    sql = "SELECT item, SUM({}) FROM data WHERE item <> 'Tea' GROUP BY item ORDER BY item"

    assert "Use to_number(weight, 'kg')" in ask(_GOODS, sql.format("to_number(weight)"))
    assert ask(_GOODS, sql.format("to_number(weight, 'kg')")) == "Rice | 7 / Salt | 1"
