"""BB-1003: a plain number got no unit because of a column that the question didn't ask for."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_PARCELS = "id,weight,weight_gross\n1,2 kg,500 g\n2,15,15\n3,3 kg,700 g\n4,1 kg,600 g\n"
_HIKES = "day,distance,climb\nMo,5 km,300 m\nTu,15,15\nWe,7 km,450 m\nTh,9 km,200 m\n"
_KM, _M = "SUM(to_number(distance, 'km'))", "SUM(to_number(climb, 'm'))"


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_PARCELS, "SELECT SUM(to_number(weight_gross, 'g')) FROM data", "1815"),
        (_PARCELS, "SELECT SUM(to_number(\"weight_gross\", 'g')) FROM data", "1815"),
        (_PARCELS, "SELECT SUM(to_number(weight, 'kg')) FROM data", "21"),
        (_HIKES, f"SELECT {_KM}, {_M} FROM data", "36 | 965"),
        (_HIKES, "SELECT SUM(to_number(d.distance, 'km')) FROM data d WHERE climb <> ''", "36"),
        (_HIKES, f"SELECT {_KM} FROM (SELECT * FROM data)", "36"),
    ],
)
def test_a_plain_number_has_the_unit_of_the_asked_column(
    ask: Ask, table: str, sql: str, rows: str
) -> None:
    """The 15 is in both columns, once as a small unit and once as a large one."""
    assert ask(table, sql) == rows


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(to_number(distance, 'm') + to_number(climb, 'm')) FROM data",
        "WITH t AS (SELECT climb AS distance, distance AS climb FROM data) "
        "SELECT SUM(to_number(distance, 'km')) FROM t",
        "WITH t(day, climb, distance) AS (SELECT * FROM data) "
        "SELECT SUM(to_number(distance, 'km')) FROM t",
        "SELECT SUM(to_number(distance || '', 'km')), SUM(to_number(climb, 'km')) FROM data",
        "SELECT SUM(to_number(TRIM(distance), 'km')), SUM(to_number(climb, 'km')) FROM data",
        "SELECT SUM(to_number(distance, 'km')) FROM (SELECT climb distance, distance x FROM data)",
        "SELECT SUM(to_number(distance, 'km')) FROM "
        '(SELECT climb AS "distance", distance AS x FROM data)',
        "SELECT SUM(to_number(distance, 'km')) FROM "
        "(SELECT distance FROM data UNION ALL SELECT climb FROM data)",
    ],
)
def test_a_unit_that_the_question_leaves_open_is_not_guessed(ask: Ask, sql: str) -> None:
    assert "'15' has no unit" in ask(_HIKES, sql)
