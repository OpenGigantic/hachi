"""BB-1016: the length of each shift was empty, without a word."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_LATE = "Name;Von;Bis\nAnn;11.30;19.15\nBen;11.00;18.30\nCem;11.15;19.30\n"
_EARLY = "Name;Von;Bis\nAnn;7.15;15.45\nBen;8.45;16.15\nCem;9.15;17.45\n"
_LENGTH = (
    "SELECT Name, ROUND((julianday(replace(Bis, '.', ':')) - julianday(replace(Von, '.', ':'))) "
    "* 24, 2) FROM data"
)


@pytest.mark.parametrize("table", [_LATE, _EARLY])
def test_times_with_another_sign_are_asked_about(ask: Ask, table: str) -> None:
    assert "Use to_number(Von, 'h:mm') for the hours" in ask(table, _LENGTH)


def test_the_advice_gives_the_lengths(ask: Ask) -> None:
    length = "SELECT Name, to_number(Bis, 'h:mm') - to_number(Von, 'h:mm') FROM data"

    assert ask(_LATE, length) == "Ann | 7.75 / Ben | 7.5 / Cem | 8.25"
    assert ask(_EARLY, length) == "Ann | 8.5 / Ben | 7.5 / Cem | 8.5"


def test_other_texts_with_a_point_are_answered(ask: Ask) -> None:
    table = "item,price\nTea,7.15\nJam,8.95\nOil,9.61\n"

    assert ask(table, "SELECT replace(price, '.', ',') FROM data") == "7,15 / 8,95 / 9,61"
