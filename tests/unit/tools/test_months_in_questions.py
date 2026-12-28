"""Questions that compare the month of a date, as strftime writes it."""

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


def _table(cells: tuple[str, ...]) -> str:
    return "id;due\n" + "".join(f"{number};{cell}\n" for number, cell in enumerate(cells, 1))


@pytest.mark.parametrize("cells", [_DAY_FIRST, _MONTH_FIRST, _SORTABLE, _MIXED])
@pytest.mark.parametrize("month", ["= '2026-03'", "IN ('2026-03', '2026-05')", "LIKE '2026-03'"])
def test_a_month_is_compared_with_a_month(ask: Ask, cells: tuple[str, ...], month: str) -> None:
    """BB-935: that was refused with the advice to write '2026-03-01', which finds nothing."""
    sql = f"SELECT COUNT(*) FROM data WHERE strftime('%Y-%m', to_date(due)) {month}"

    assert ask(_table(cells), sql) == "2"


def test_a_month_in_another_form_is_not_overlooked(ask: Ask) -> None:
    sql = "SELECT COUNT(*) FROM data WHERE strftime('%Y-%m', to_date(due)) = '03/2026'"

    assert "write '2026-03' instead of '03/2026'" in ask(_table(_DAY_FIRST), sql)
