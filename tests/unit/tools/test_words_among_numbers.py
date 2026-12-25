"""Questions about a column of numbers in which some cells are a word, such as TBD."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_PLAIN = "item,price\na,950\nb,1200\nc,12500\nd,TBD\ne,300\n"
_AMOUNTS = 'item,price\na,950\nb,"1,200"\nc,"12,500"\nd,TBD\ne,300\n'
_WORDS = 'item,price\na,$950\nb,"$1,200"\nc,"$12,500"\nd,free\ne,on request\nf,$300\n'
_ROOMS = "name,room\na,101\nb,12a\nc,7\nd,B3\ne,1020\nf,33\n"


@pytest.mark.parametrize("table", [_PLAIN, _AMOUNTS, _WORDS], ids=["plain", "amounts", "words"])
@pytest.mark.parametrize(
    ("sql", "right"),
    [
        ("SELECT item FROM data ORDER BY {} DESC LIMIT 1", "c"),
        ("SELECT MAX({}) FROM data", "12500"),
        ("SELECT MIN({}) FROM data", "300"),
        ("SELECT COUNT(*) FROM data WHERE {} > 1000", "2"),
        ("SELECT COUNT(*) FROM data WHERE {} < 1000", "2"),
        ("SELECT AVG({}) FROM data", "3737.5"),
        ("SELECT MIN(CAST({} AS REAL)) FROM data", "300"),
        ("SELECT AVG({} * 1.0) FROM data", "3737.5"),
        ("SELECT SUM({}) / COUNT(*) FROM data WHERE {} IS NOT NULL", "3737.5"),
    ],
)
def test_a_word_among_the_numbers_does_not_change_the_answer(
    ask: Ask, table: str, sql: str, right: str
) -> None:
    """BB-884: MAX was TBD, each price was above 1000, and TBD counted as 0 in the average."""
    refused = ask(table, sql.replace("{}", "price"))

    assert refused.startswith("Error")
    assert "Use to_number(price)" in refused
    assert ask(table, sql.replace("{}", "to_number(price)")).startswith(right)


@pytest.mark.parametrize(
    ("sql", "right"),
    [
        ("SELECT item FROM data WHERE {} > (SELECT AVG(to_number(price)) FROM data)", "c"),
        ("WITH t AS (SELECT MIN({}) AS low FROM data) SELECT 1 FROM t WHERE low < 900", "1"),
        (
            "SELECT CASE WHEN {} > 1000 THEN 'high' ELSE 'low' END AS k, COUNT(*) FROM data "
            "GROUP BY k ORDER BY k",
            "high | 2 / low | 3",
        ),
    ],
)
def test_a_word_does_not_change_an_answer_in_two_steps(ask: Ask, sql: str, right: str) -> None:
    refused = ask(_PLAIN, sql.replace("{}", "price"))

    assert "Use to_number(price)" in refused
    assert ask(_PLAIN, sql.replace("{}", "to_number(price)")).startswith(right)


def test_a_sum_is_answered_and_names_what_has_no_number(ask: Ask) -> None:
    answer = ask(_PLAIN, "SELECT SUM(price) FROM data")

    assert answer.startswith("14950")
    assert "'TBD' counted as 0" in answer


@pytest.mark.parametrize(
    ("sql", "right"),
    [
        ("SELECT item FROM data WHERE price = 'TBD'", "d"),
        ("SELECT price FROM data WHERE item = 'd'", "TBD"),
        ("SELECT COUNT(*) FROM data WHERE price <> 'TBD'", "4"),
        ("SELECT COUNT(DISTINCT CAST(price AS TEXT)) FROM data", "5"),
        ("SELECT COUNT(CAST(price AS TEXT)) FROM data", "5"),
        ("SELECT COUNT(*) FROM data WHERE CAST(price AS TEXT) IS NULL", "0"),
        ("SELECT COALESCE(price, 'none') FROM data WHERE item = 'd'", "TBD"),
        ("SELECT price, COUNT(*) FROM data WHERE item > 'c' GROUP BY price", "300 | 1 / TBD | 1"),
        ("SELECT CASE price WHEN 'TBD' THEN 'open' ELSE 'known' END FROM data LIMIT 1", "known"),
        ("SELECT COUNT(*) FROM data WHERE price = 950", "1"),
        ("SELECT AVG(price) FROM data WHERE price <> 'TBD'", "3737.5"),
        ("SELECT item FROM data ORDER BY CAST(price AS TEXT) LIMIT 1", "b"),
    ],
)
def test_the_words_themselves_can_be_asked_for(ask: Ask, sql: str, right: str) -> None:
    assert ask(_PLAIN, sql) == right


def test_a_word_is_not_the_lowest_price(ask: Ask) -> None:
    answer = ask(_PLAIN, "SELECT item FROM data ORDER BY to_number(price) LIMIT 1")

    assert "Write to_number(price) NULLS LAST" in answer
    right = "SELECT item FROM data ORDER BY to_number(price) NULLS LAST LIMIT 1"
    assert ask(_PLAIN, right).startswith("e")


@pytest.mark.parametrize(
    ("sql", "right"),
    [
        ("SELECT name FROM data ORDER BY room LIMIT 1", "a"),
        ("SELECT MAX(room) FROM data", "B3"),
        ("SELECT COUNT(*) FROM data WHERE room > '12'", "4"),
    ],
)
def test_codes_with_digits_stay_texts(ask: Ask, sql: str, right: str) -> None:
    assert ask(_ROOMS, sql) == right
