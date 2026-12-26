"""BB-1020: a question for names that differ only in capital letters was refused."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_NAMES = (
    "id,old_name,new_name\n1,iphone,iPhone\n2,Pixel,Pixel\n3,Galaxy,Galaxy S\n4,macbook,MacBook\n"
)


@pytest.mark.parametrize(
    ("condition", "rows"),
    [
        ("LOWER(old_name) = LOWER(new_name) AND old_name <> new_name", "1 / 4"),
        ("new_name != old_name AND UPPER(old_name) = UPPER(new_name)", "1 / 4"),
        ("old_name <> new_name AND old_name = new_name COLLATE NOCASE", "1 / 4"),
        ("old_name <> new_name AND new_name COLLATE NOCASE = old_name", "1 / 4"),
        ("old_name = new_name OR LOWER(old_name) <> LOWER(new_name)", "2 / 3"),
    ],
)
def test_the_difference_itself_is_answered(ask: Ask, condition: str, rows: str) -> None:
    assert ask(_NAMES, f"SELECT id FROM data WHERE {condition}") == rows


def test_a_case_can_name_the_difference(ask: Ask) -> None:
    question = (
        "SELECT CASE WHEN old_name = new_name THEN 'same' "
        "WHEN LOWER(old_name) = LOWER(new_name) THEN 'letters' ELSE 'other' END FROM data"
    )

    assert ask(_NAMES, question) == "letters / same / other / letters"


@pytest.mark.parametrize(
    "question",
    [
        "SELECT id FROM data WHERE old_name = new_name",
        "SELECT id, LOWER(old_name) FROM data WHERE old_name <> new_name",
        "SELECT id FROM data WHERE old_name = new_name AND LOWER(old_name) <> 'pixel'",
    ],
)
def test_other_comparisons_are_still_refused(ask: Ask, question: str) -> None:
    assert "have the same text in several spellings" in ask(_NAMES, question)


def test_a_case_with_a_value_still_compares_the_letters(ask: Ask) -> None:
    """BB-1046: UPPER in the condition switched the check off for ``CASE winner WHEN home``."""
    games = "home,away,winner\nLions,Bears,LIONS\nHawks,Lions,Hawks\nBears,Hawks,HAWKS\n"
    sql = (
        "SELECT CASE {} WHEN {} THEN 'home' ELSE 'away' END FROM data "
        "WHERE UPPER(winner) = UPPER(home) OR UPPER(winner) = UPPER(away)"
    )

    assert "have the same text in several spellings" in ask(games, sql.format("winner", "home"))
    assert ask(games, sql.format("LOWER(winner)", "LOWER(home)")) == "home / home / away"
