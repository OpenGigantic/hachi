"""BB-910: columns whose amounts have several units, one of which can't be converted."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_FILES = "name,size\na,1.2 KB\nb,850 B\nc,3 MB\nd,12 bytes\n"
_WEIGHTS = "id,weight\n1,2 kg\n2,900 g\n3,3 stone\n4,1.5 kg\n"
_ROOMS = "id,room\n1,12 B\n2,3 B\n3,101 B\n"
_HOUSES = "id,room\n1,12\n2,12 B\n3,9\n4,101\n"


@pytest.mark.parametrize(
    ("sql", "answer"),
    [
        ("SELECT name FROM data ORDER BY size", "d / b / a / c"),
        ("SELECT MAX(size), MIN(size) FROM data", "3 MB | 12 bytes"),
        ("SELECT name FROM data WHERE size > '1 KB' ORDER BY size", "a / c"),
        ("SELECT SUM(to_number(size, 'B')) FROM data", "3002062"),
        ("SELECT SUM(to_number(size, 'KB')) FROM data", "3002.062"),
    ],
)
def test_a_byte_beside_a_megabyte_is_an_amount(ask: Ask, sql: str, answer: str) -> None:
    """``MAX(size)`` was 850 B, and the sum left it out."""
    assert ask(_FILES, sql) == answer


@pytest.mark.parametrize(
    ("sql", "answer"),
    [
        ("SELECT room FROM data ORDER BY room", "101 B / 12 B / 3 B"),
        ("SELECT id FROM data WHERE room = '3 B'", "2"),
        ("SELECT MAX(room) FROM data", "3 B"),
    ],
)
def test_a_room_with_a_b_stays_a_text(ask: Ask, sql: str, answer: str) -> None:
    assert ask(_ROOMS, sql) == answer


def test_a_house_with_a_b_is_like_one_with_an_a(ask: Ask) -> None:
    sql = "SELECT room FROM data ORDER BY room"

    assert ask(_HOUSES, sql) == "101 / 12 / 12 B / 9"
    assert ask(_HOUSES.replace("B", "A"), sql) == "101 / 12 / 12 A / 9"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM data ORDER BY weight DESC LIMIT 1",
        "SELECT MAX(weight) FROM data",
        "SELECT id FROM data WHERE weight > '1 kg'",
    ],
)
def test_the_order_of_letters_is_not_the_order_of_weights(ask: Ask, sql: str) -> None:
    """900 g was the highest of 2 kg, 900 g, 3 stone, and 1.5 kg."""
    refused = ask(_WEIGHTS, sql)

    assert "letter by letter" in refused
    assert "to_number(weight, 'kg'), which converts all but texts such as '3 stone'" in refused


def test_the_way_out_works_and_names_what_it_leaves_out(ask: Ask) -> None:
    sql = "SELECT id FROM data ORDER BY to_number(weight, 'kg') DESC LIMIT 1"

    answer = ask(_WEIGHTS, sql)

    assert answer.startswith("1")
    assert "to_number found no number in '3 stone'" in answer


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM data ORDER BY price DESC LIMIT 1",
        "SELECT MAX(price) FROM data",
        "SELECT id FROM data WHERE price > 1000",
    ],
)
def test_the_same_word_in_most_cells_does_not_hide_the_numbers(ask: Ask, sql: str) -> None:
    """BB-913: The highest price was TBD, and without it 950 was above 1200."""
    table = "id,price\n1,TBD\n2,TBD\n3,950\n4,TBD\n5,1200\n6,TBD\n"
    assert "Use to_number(price)" in ask(table, sql)
    right = {"MAX(price)": "MAX(to_number(price))", " price ": " to_number(price) "}
    for old, new in right.items():
        sql = sql.replace(old, new)
    assert ask(table, sql.replace("DESC", "DESC NULLS LAST")).split(" / ")[0] in ("5", "1200")


def test_many_different_texts_beside_a_few_numbers_stay_texts(ask: Ask) -> None:
    """A column of names in which two people wrote a number is no column of numbers."""
    names = ("Ada", "Bo", "Cy", "Di", "10", "9")
    table = "id,name\n" + "".join(f"{n},{name}\n" for n, name in enumerate(names))
    assert ask(table, "SELECT MAX(name) FROM data") == "Di"


@pytest.mark.parametrize(
    ("condition", "count"),
    [
        ("COALESCE(price, '') = ''", "1"),
        ("IFNULL(price, '') == ''", "1"),
        ("COALESCE(price, '') <> ''", "3"),
        ("IFNULL(price, '') != ''", "3"),
        ("price >= ''", "3"),
    ],
)
def test_an_empty_text_is_not_always_a_limit(ask: Ask, condition: str, count: str) -> None:
    """BB-929: a question for the empty cells was told that it goes letter by letter."""
    table = 'id,price\n1,"1,200.00"\n2,950.00\n3,\n4,$30.50\n'

    assert ask(table, f"SELECT COUNT(*) FROM data WHERE {condition}") == count
