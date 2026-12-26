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
        "CASE TRUE WHEN done THEN 1 ELSE 0 END",
        "CASE false WHEN done THEN 0 ELSE 1 END",
        "CASE 1 WHEN done THEN 1 ELSE 0 END",
    ],
)
def test_a_condition_behind_when_is_no_text(ask: Ask, sql: str) -> None:
    assert _TEXTS in ask(_CUP, f"SELECT {sql} FROM data")


@pytest.mark.parametrize(
    ("sql", "better", "rows"),
    [
        (
            "SUM(CASE winner WHEN home THEN 1 ELSE 0 END)",
            "SUM(CASE LOWER(winner) WHEN LOWER(home) THEN 1 ELSE 0 END)",
            "2",
        ),
        (
            "SUM(CASE \"winner\" WHEN '-' THEN 5 WHEN data.away THEN 1 ELSE 0 END)",
            "SUM(CASE LOWER(winner) WHEN '-' THEN 5 WHEN LOWER(away) THEN 1 ELSE 0 END)",
            "2",
        ),
    ],
)
def test_two_columns_in_a_case_can_have_other_spellings(
    ask: Ask, sql: str, better: str, rows: str
) -> None:
    """BB-1008: Bern isn't BERN, so a win at home was missing."""
    games = "1,Bern,Basel,Bern\n2,Basel,Zug,ZUG\n3,Zug,Bern,Bern\n4,Bern,Zug,BERN\n"
    cup = f"nr,home,away,winner\n{games}"

    assert "the same text in several spellings" in ask(cup, f"SELECT {sql} FROM data")
    assert ask(cup, f"SELECT {better} FROM data") == rows


def test_two_columns_with_their_own_texts_are_not_compared(ask: Ask) -> None:
    shirts = "nr,sex,size\n1,m,M\n2,f,M\n3,m,L\n"
    sql = "SELECT CASE sex WHEN 'm' THEN size END FROM data ORDER BY nr"

    assert ask(shirts, sql) == "M /  / L"
