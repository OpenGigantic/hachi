"""BB-1040: ``date(Start, '+' || Days || ' days')`` was refused, because ``+`` is no modifier."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_TASKS = "Task,Start,Days\nA,2025-01-10,3\nB,2025-02-27,10\n"


@pytest.mark.parametrize(
    ("due", "rows"),
    [
        ("date(Start, '+' || Days || ' days')", "A | 2025-01-13 / B | 2025-03-09"),
        ("date(Start, '-' || to_number(Days) || ' day')", "A | 2025-01-07 / B | 2025-02-17"),
        ("date(Start, Days || ' days')", "A | 2025-01-13 / B | 2025-03-09"),
        ("strftime('%d.%m.', Start, '+' || Days || ' days')", "A | 13.01. / B | 09.03."),
    ],
)
def test_days_from_a_column_are_added(ask: Ask, due: str, rows: str) -> None:
    assert ask(_TASKS, f"SELECT Task, {due} FROM data") == rows


@pytest.mark.parametrize("modifier", ["+3 dayz", "yyyy-mm-dd", "+"])
def test_an_unknown_modifier_is_refused(ask: Ask, modifier: str) -> None:
    refused = ask(_TASKS, f"SELECT date(Start, '{modifier}') FROM data")

    assert f"'{modifier}' isn't a modifier that date(...) knows" in refused
