"""BB-998: in CASE winner WHEN home, home is a value to compare, and not a condition."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_CUP = "nr;home;away;winner;done\n1;Bern;Basel;Bern;yes\n2;Basel;Zug;Zug;no\n3;Zug;Bern;Bern;yes\n"
_TEXTS = "SQLite takes no text for true"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("CASE winner WHEN home THEN 'home' WHEN away THEN 'away' END", "home / away / away"),
        ("CASE winner WHEN home THEN 1 ELSE CASE winner WHEN away THEN 2 END END", "1 / 2 / 2"),
        ("CASE nr WHEN 1 THEN CASE WHEN done = 'yes' THEN 'a' END WHEN 2 THEN 'b' END", "a / b / "),
        ("CASE (winner) WHEN home THEN 1 ELSE 0 END", "1 / 0 / 0"),
    ],
)
def test_a_value_behind_when_is_compared(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_CUP, f"SELECT {sql} FROM data ORDER BY nr") == rows


@pytest.mark.parametrize(
    "sql",
    [
        "CASE WHEN done THEN 1 ELSE 0 END",
        "CASE nr WHEN 1 THEN CASE WHEN done THEN 'a' END WHEN 2 THEN 'b' END",
        "CASE WHEN CASE nr WHEN 1 THEN 1 END THEN 'a' WHEN done THEN 'b' END",
        "CASE nr WHEN 1 THEN 0 END, CASE\nWHEN done THEN 1 END",
    ],
)
def test_a_condition_behind_when_is_no_text(ask: Ask, sql: str) -> None:
    assert _TEXTS in ask(_CUP, f"SELECT {sql} FROM data")
