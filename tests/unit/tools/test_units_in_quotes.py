"""BB-1028: for ``'2 kg'`` beside grams, the tool said to write 2."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_BOTH = "Item,Qty\nFlour,2 kg\nRice,1.5 kg\nSaffron,5 g\nPepper,250 g\nSalt,500 g\n"
_GRAMS = "Item,Qty\nTea,500 g\nRice,900 g\nSalt,2500 g\n"
_LENGTHS = "Item,Qty\nPromo,45 min\nTalk,90 min\nFilm,150 min\n"


@pytest.mark.parametrize(
    ("table", "condition", "text", "number", "rows"),
    [
        (_BOTH, "to_number(Qty, 'g') BETWEEN 100 AND {}", "2 kg", "2000", "Flour,Rice,Pepper,Salt"),
        (_BOTH, "to_number(Qty, 'kg') <= {}", "250 g", "0.25", "Saffron,Pepper"),
        (_BOTH, "{} <= to_number(Qty, 'g')", "1.5 kg", "1500", "Flour,Rice"),
        (_BOTH, "to_number(Qty, 'g') = {}", "500 g", "500", "Salt"),
        (_BOTH, "to_number(Qty, 'g') < {}", "250", "250", "Saffron"),
        (_GRAMS, "to_number(Qty) < {}", "1 kg", "1000", "Tea,Rice"),
        (_LENGTHS, "to_number(Qty) >= {}", "1.5 h", "90", "Talk,Film"),
    ],
)
def test_an_amount_in_quotes_keeps_its_size(  # noqa: PLR0913, PLR0917 (one table of cases)
    ask: Ask, table: str, condition: str, text: str, number: str, rows: str
) -> None:
    question = f"SELECT Item FROM data WHERE {condition}"  # noqa: S608 (constants)

    assert f"which is {number} for {text!r}." in ask(table, question.format(f"'{text}'"))
    assert ask(table, question.format(number)) == rows.replace(",", " / ")


def test_a_sum_in_quotes_keeps_its_size(ask: Ask) -> None:
    question = "SELECT CASE WHEN SUM(to_number(Qty, 'g')) > {} THEN 'much' END FROM data"

    assert "which is 4000 for '4 kg'." in ask(_BOTH, question.format("'4 kg'"))
    assert ask(_BOTH, question.format("4000")) == "much"


def test_a_long_number_is_converted_in_the_question(ask: Ask) -> None:
    question = "SELECT Item FROM data WHERE to_number(Qty, 'lb') < {}"

    assert "Write to_number('300 g', 'lb') there" in ask(_BOTH, question.format("'300 g'"))
    assert ask(_BOTH, question.format("to_number('300 g', 'lb')")) == "Saffron / Pepper"


@pytest.mark.parametrize(
    ("condition", "number"),
    [
        ("ROUND(to_number(Net) / 1000.0, 1) > '1 kg'", 1),
        ("'1 kg' < to_number(Net) / 1000", 1),
        ("0.001 * to_number(Net) > '1 kg'", 1),
        ("to_number(Net) > '1 kg'", 1000),
    ],
)
def test_a_calculated_number_can_have_the_unit_already(
    ask: Ask, condition: str, number: int
) -> None:
    table = "Item,Net\nTea,500 g\nRice,900 g\nSalt,2500 g\nOats,1200 g\n"
    text = "'1 kg'"

    assert f"which is {number} for {text}." in ask(
        table, f"SELECT Item FROM data WHERE {condition}"
    )
    better = condition.replace(text, str(number))
    assert ask(table, f"SELECT Item FROM data WHERE {better}") == "Salt / Oats"
