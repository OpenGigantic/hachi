"""Versions, and places in a list such as 1.10, which are neither numbers nor plain texts."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING

import pytest

from hachi.tools._dotted_numbers import compare_parts

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_RELEASES = "version,n\n3.9,1\n3.10,2\n3.1,4\n3.11,8\n"
_TAGS = "tag_version,n\nv1.9.0,1\nv1.10.0-rc1,2\nv1.10.0,4\nv1.2.10,8\n"
_WORKS = "pos,work,cost\n1.1,Dig,100\n1.2,Pour,200\n1.10,Roof,300\n"
_OUTLINE = "a,n\n1.8,1\n1.9,2\n1.10,4\n1.11,8\n2.1,16\n"
_CLAUSES = "a,n\n1,1\n1.1,2\n1.1.9,4\n1.1.10,8\n1.2,16\n"


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_RELEASES, "SELECT version FROM data ORDER BY version DESC LIMIT 1", "3.11"),
        (_RELEASES, "SELECT MAX(version), MIN(version) FROM data", "3.11 | 3.1"),
        (_RELEASES, "SELECT SUM(n) FROM data WHERE version >= '3.9'", "11"),
        (_TAGS, "SELECT n FROM data ORDER BY tag_version", "8 / 1 / 2 / 4"),
        (
            _WORKS,
            "SELECT pos, SUM(cost) FROM data GROUP BY pos",
            "1.1 | 100 / 1.2 | 200 / 1.10 | 300",
        ),
        (_WORKS, "SELECT cost FROM data WHERE pos = '1.10'", "300"),
        (_WORKS, "SELECT COUNT(DISTINCT pos) FROM data", "3"),
        (_OUTLINE, "SELECT a FROM data ORDER BY a", "1.8 / 1.9 / 1.10 / 1.11 / 2.1"),
        (_CLAUSES, "SELECT a FROM data ORDER BY a", "1 / 1.1 / 1.1.9 / 1.1.10 / 1.2"),
    ],
)
def test_the_parts_of_a_code_give_its_order(ask: Ask, table: str, sql: str, rows: str) -> None:
    """BB-958: the newest version was 3.9, and position 1.10 was added to 1.1."""
    assert ask(table, sql) == rows


@pytest.mark.parametrize("condition", ["pos = 1.10", "1.10 = pos", "pos BETWEEN 1.10 AND 2.5"])
def test_a_code_without_quotes_is_no_code(ask: Ask, condition: str) -> None:
    refused = ask(_WORKS, f"SELECT cost FROM data WHERE {condition}")

    assert "Write it as a text: '1.10'" in refused


@pytest.mark.parametrize(
    ("cells", "total", "different"),
    [
        (("2.5", "2.25", "3.0"), "7.75", "3"),
        (("1.10", "1.1", "2.50", "2.5"), "7.2", "2"),
        (("9.90", "10.50", "9.9"), "30.3", "2"),
        (("0.5", "0.75", "1.25", "1.5"), "4", "4"),
        (("1.05", "1.5", "2.05"), "4.6", "3"),
        (("1.200.000", "850.000", "2.400.000"), "4450000", "3"),
    ],
)
def test_prices_stay_numbers(ask: Ask, cells: tuple[str, ...], total: str, different: str) -> None:
    table = "price;n\n" + "".join(f"{cell};1\n" for cell in cells)

    assert ask(table, "SELECT SUM(to_number(price)) FROM data") == total
    assert ask(table, "SELECT COUNT(DISTINCT price) FROM data") == different


@pytest.mark.parametrize(
    "name", ["item price", "releasePrice", "position (m)", "section length", "Kosten pro Pos", "x"]
)
def test_a_measure_of_a_place_is_a_number(ask: Ask, name: str) -> None:
    """By their parts, 1.2 would come before 1.15."""
    table = f"id,{name}\n1,1.15\n2,1.10\n3,1.2\n4,1.1\n"

    assert ask(table, f'SELECT id FROM data WHERE "{name}" > 1.12 ORDER BY "{name}"') == "1 / 3"


def test_the_order_of_codes() -> None:
    """Each one is above the one before it, and no two different ones are equal."""
    codes = [
        "0.9", "1.0.0-alpha", "1.0.0-beta.2", "1.0.0-rc1", "1.0.0", "1.0.1", "1.0.1a", "1.2",
        "1.2.0", "v1.10", "1.10.1", "2", "10.0.0.9", "10.0.0.10", "2026.1",
    ]  # fmt: skip

    for one, other in pairwise(codes):
        assert compare_parts(one, other) < 0 < compare_parts(other, one), (one, other)
    assert compare_parts("1.1", "1.1") == 0
    assert compare_parts("1.1", "v1.1") != 0


@pytest.mark.parametrize(
    ("name", "cells", "order"),
    [
        ("Price", "12.75|3.50|1.234.50|3.25", None),
        ("pH", "7.1|7.35|6.9.1|7.4", "6.9.1 / 7.1 / 7.35 / 7.4"),
        ("Oz", "8.5|16.90|16.9|8.25", "8.25 / 8.5 / 16.9 / 16.9"),
        ("Step", "0.5|0.25|0.125", "0.125 / 0.25 / 0.5"),
        ("Item", "0.5|0.25|0.50", "0.25 / 0.5 / 0.5"),
        ("weight", "1.8|1.9|1.10|1.11", "1.1 / 1.11 / 1.8 / 1.9"),
    ],
)
def test_one_odd_cell_makes_no_versions(ask: Ask, name: str, cells: str, order: str | None) -> None:
    """BB-969: with 1.234.50 among them, the prices were sorted as versions."""
    table = f"id;{name}\n" + "".join(f"{n};{cell}\n" for n, cell in enumerate(cells.split("|")))
    rows = ask(table, f"SELECT {name} FROM data ORDER BY {name}")

    assert rows == order if order else "to_number" in rows


@pytest.mark.parametrize(
    ("name", "cells"),
    [
        ("firmware", "1.2.3|1.9.1|1.10.0"),
        ("x", "1.1|1.1.1|1.1.2|1.2"),
        ("Item", "2.1|1.1.2|1.3|1.10"),
        ("python", "3.9|3.10|3.8|3.11.2|3.12"),
        ("python", "3.12|3.10|3.11|3.9.18"),
        ("python", "3.9|3.10|3.8|3.12"),
        ("app", "1.9|1.10|1.10.1|2.0|1.2"),
        ("Step", "1.1|1.2|1.9|1.10|2.1"),
        ("OZ", "1.1|1.3|1.10|2.1|2.4"),
        ("Section", "0.1|0.2|0.10|1.1|1.2|1.10"),
        ("OZ", "01.01.0010|01.01.0020|01.02.0010"),
        ("Pos", "0.1|0.2|0.3|0.4|0.5|0.6|0.7|0.8|0.9|0.10"),
    ],
)
def test_a_list_with_deeper_places_keeps_its_order(ask: Ask, name: str, cells: str) -> None:
    table = f"id;{name}\n" + "".join(f"{n};{cell}\n" for n, cell in enumerate(cells.split("|")))
    rows = ask(table, f"SELECT {name} FROM data ORDER BY {name}").split(" / ")

    assert sorted(rows) == sorted(cells.split("|"))
    assert rows == sorted(rows, key=lambda cell: [int(part) for part in cell.split(".")])
