"""Questions that give SQLite's date functions a modifier, such as '+7 days'."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_DAY_FIRST = ("05/03/2026", "28/02/2026", "17/03/2026", "03/09/2026", "03/04/2026")


def _table(cells: tuple[str, ...]) -> str:
    return "id;due\n" + "".join(f"{number};{cell}\n" for number, cell in enumerate(cells, 1))


def test_a_form_is_no_modifier(ask: Ask) -> None:
    """BB-936: the five newest orders were the first five, because each date was missing."""
    iso = "substr(due, 7, 4) || '-' || substr(due, 4, 2) || '-' || substr(due, 1, 2)"
    sql = f"SELECT id FROM data ORDER BY datetime({iso}, {{}}) DESC LIMIT 1"

    refused = ask(_table(_DAY_FIRST), sql.replace("{}", "'yyyy-mm-dd'"))

    assert "'yyyy-mm-dd' isn't a modifier that datetime(...) knows" in refused
    assert ask(_table(_DAY_FIRST), sql.replace("{}", "'start of day'")) == "4"


@pytest.mark.parametrize("modifier", ["+7 days", "-1 month", "start of month", "weekday 1"])
def test_modifiers_are_no_mistake(ask: Ask, modifier: str) -> None:
    sql = f"SELECT date('2026-03-05', '{modifier}') IS NULL, datetime(1767225600, 'unixepoch')"

    assert ask(_table(_DAY_FIRST), sql) == "0 | 2026-01-01 00:00:00"
