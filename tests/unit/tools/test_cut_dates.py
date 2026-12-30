"""BB-937: "orders from March" were those from the 3rd day of each month."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_DAY_FIRST = ("05/03/2026", "28/02/2026", "17/03/2026", "03/09/2026", "03/04/2026")
_MONTH_FIRST = ("3/5/2026", "2/28/2026", "3/17/2026", "10/3/2026", "4/1/2026")
_SORTABLE = ("2026-03-05", "2026-02-28", "2026-03-17", "2026-09-03", "2026-04-03")
_MIXED = ("2026-03-05", "28.02.2026", "17. März 2026", "3.9.2026", "2026-04-03")
_OPEN = ("05/03/2026", "02/03/2026", "03/09/2026")


def _table(cells: tuple[str, ...]) -> str:
    return "id;due\n" + "".join(f"{number};{cell}\n" for number, cell in enumerate(cells, 1))


@pytest.mark.parametrize(
    ("cells", "condition", "why"),
    [
        (_DAY_FIRST, "due LIKE '03/%' AND due LIKE '%2026'", "doesn't find '05/03/2026'"),
        (_DAY_FIRST, "due LIKE '%2026-03%'", "doesn't find '05/03/2026'"),
        (_DAY_FIRST, "substr(due, 1, 2) = '03'", "substr(due, 1, 2) is the day: '05'"),
        (_DAY_FIRST, "substr(due, 6, 2) = '03'", "is '/2' for '05/03/2026'"),
        (_MONTH_FIRST, "due LIKE '%/3/2026'", "doesn't find '3/5/2026', which is 2026-03-05"),
        (_MONTH_FIRST, "substr(due, 1, 2) = '03'", "is '3/' for '3/5/2026', which is 2026-03-05"),
        (_MONTH_FIRST, "split_part(due, '/', 1) = '03'", "which is 2026-03-05, and never '03'"),
        (_DAY_FIRST, "split_part(due, '/', 2) IN ('3', '4')", "is '03' for '05/03/2026'"),
        (_SORTABLE, "due LIKE '%.03.2026'", "doesn't find '2026-03-05'"),
        (_MIXED, "due LIKE '2026-03%'", "doesn't find '17. März 2026', which is 2026-03-17"),
        (_MIXED, "due LIKE '%März%'", "doesn't find '2026-03-05'"),
        (_MIXED, "split_part(due, '-', 2) = '03'", "but '' for '28.02.2026'"),
        (_OPEN, "due LIKE '03/%'", "'05/03/2026' can be two days"),
    ],
)
def test_a_part_that_is_no_month_is_not_taken_for_one(
    ask: Ask, cells: tuple[str, ...], condition: str, why: str
) -> None:
    refused = ask(_table(cells), f"SELECT COUNT(*) FROM data WHERE {condition}")

    assert why in refused
    assert "strftime('%Y-%m', to_date(due)) = '2026-03'" in refused


@pytest.mark.parametrize(
    ("cells", "sql", "rows"),
    [
        (_DAY_FIRST, "SELECT COUNT(*) FROM data WHERE due LIKE '%/03/2026'", "2"),
        (_DAY_FIRST, "SELECT COUNT(*) FROM data WHERE substr(due, 4, 2) = '03'", "2"),
        (_DAY_FIRST, "SELECT COUNT(*) FROM data WHERE split_part(due, '/', 2) = '03'", "2"),
        (_DAY_FIRST, "SELECT COUNT(*) FROM data WHERE due LIKE '%2025'", "0"),
        (_DAY_FIRST, "SELECT COUNT(*) FROM data WHERE CAST(due AS TEXT) LIKE '03/%'", "2"),
        (_MONTH_FIRST, "SELECT COUNT(*) FROM data WHERE due LIKE '3/%/2026'", "2"),
        (_MONTH_FIRST, "SELECT COUNT(*) FROM data WHERE split_part(due, '/', 1) = '3'", "2"),
        (_MONTH_FIRST, "SELECT COUNT(*) FROM data WHERE split_part(due, '/', 1) = '5'", "0"),
        (_SORTABLE, "SELECT COUNT(*) FROM data WHERE due LIKE '2026-03%'", "2"),
        (_SORTABLE, "SELECT COUNT(DISTINCT substr(due, 1, 7)) FROM data", "4"),
        (_SORTABLE, "SELECT COUNT(*) FROM data WHERE due LIKE '20%'", "5"),
        (
            _MIXED[:2],
            "SELECT COUNT(*) FROM data WHERE due LIKE '%.02.2026' OR due LIKE '2026-02%'",
            "1",
        ),
        (
            _MIXED,
            "SELECT COUNT(*) FROM (SELECT to_date(due) d FROM data) WHERE substr(d, 6, 2) = '03'",
            "2",
        ),
        (
            _DAY_FIRST,
            "SELECT MIN(substr(due, 7, 4) || '-' || substr(due, 4, 2) || '-' || substr(due, 1, 2)) "
            "FROM data",
            "2026-02-28",
        ),
    ],
)
def test_a_part_that_is_the_same_in_each_date_can_be_cut_out(
    ask: Ask, cells: tuple[str, ...], sql: str, rows: str
) -> None:
    assert ask(_table(cells), sql) == rows
