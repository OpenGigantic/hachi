"""BB-902: right questions that were refused because a second answer differed for another reason."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]


def _write(name: str, cells: str) -> str:
    rows = (f"{number},{cell}\n" for number, cell in enumerate(cells.split(), 1))
    return "".join([f"id,{name}\n", *rows])


_PRICES = (
    'name,price\nTea,"1,200.50 €"\nCup,950.00 €\nJar,"2,000.00 €"\nPen,80.00 €\nInk,700.00 €\n'
)
_PLACES = _write("place", "1 2 DNF 3 DNS DNF 4 5 6")
_SIZES = _write("size,stock", "S,4 38,9 40,2 S,7 38,1 40,8 38,3")
_CODES = _write("status", "200 404 timeout 200 404 timeout 200 500")
_GRADES = "name;grade\nAnna;1,3\nBen;2,0\nCem;2,0\nDora;3,7\n"
_SWISS = "name,price\nA,1'470.35\nB,95.00\nC,2'000.00\n"
_SOME_FREE = 'name,price\nTea,"1,200 €"\nCup,TBD\nPen,95 €\nJar,"1,200 €"\nInk,TBD\n'


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name, price FROM data ORDER BY RANDOM() LIMIT 3",
        "SELECT name, to_number(price) FROM data ORDER BY RANDOM() LIMIT 3",
        "SELECT name, to_number(price) * (julianday('now') - 2460000) FROM data LIMIT 3",
        "SELECT name, price, CURRENT_TIMESTAMP FROM data LIMIT 3",
    ],
)
def test_a_question_that_differs_each_time_is_answered(ask: Ask, sql: str) -> None:
    assert ask(_PRICES, sql).count(" / ") == 2


@pytest.mark.parametrize(
    ("table", "sql", "answer"),
    [
        (
            _PLACES,
            "SELECT place, COUNT(*) FROM data GROUP BY 1",
            "1 | 1 / 2 | 1 / 3 | 1 / 4 | 1 / 5 | 1 / 6 | 1 / DNF | 2 / DNS | 1",
        ),
        (
            _SIZES,
            "WITH t AS (SELECT id, size AS s FROM data) SELECT COUNT(*) FROM t WHERE s = 'S'",
            "2",
        ),
        (
            _SIZES,
            "SELECT size, stock FROM data WHERE (size, stock) IN"
            " (SELECT size, MAX(stock) FROM data GROUP BY size) ORDER BY stock",
            "S | 7 / 40 | 8 / 38 | 9",
        ),
        (
            _SIZES,
            "SELECT id, CASE size WHEN '38' THEN 'M' WHEN 'S' THEN 'small' ELSE '?' END"
            " FROM data ORDER BY id LIMIT 3",
            "1 | small / 2 | M / 3 | ?",
        ),
        (
            _SIZES,
            "SELECT size, stock FROM (SELECT size, stock, ROW_NUMBER() OVER"
            " (PARTITION BY size ORDER BY stock DESC) AS n FROM data) WHERE n = 1 ORDER BY stock",
            "S | 7 / 40 | 8 / 38 | 9",
        ),
        (
            _GRADES,
            "SELECT name, CASE grade WHEN '2,0' THEN 'good' WHEN '1,3' THEN 'best' ELSE '?' END"
            " FROM data",
            "Anna | best / Ben | good / Cem | good / Dora | ?",
        ),
        (_GRADES, "SELECT COUNT(NULLIF(grade, '2,0')) FROM data", "2"),
        (_SWISS, "SELECT name FROM data WHERE price = '1''470.35'", "A"),
        (_SWISS, "SELECT name FROM data WHERE price >= '1''470.35'", "A / C"),
    ],
)
def test_words_and_texts_from_the_file_are_no_mistake(
    ask: Ask, table: str, sql: str, answer: str
) -> None:
    assert ask(table, sql) == answer


def test_rows_that_tie_can_come_in_any_order(ask: Ask) -> None:
    sql = "SELECT status, COUNT(*) AS n FROM data GROUP BY status ORDER BY n DESC"
    counts = Counter({"200 | 3": 1, "404 | 2": 1, "timeout | 2": 1, "500 | 1": 1})

    assert Counter(ask(_CODES, sql).split(" / ")) == counts
    assert ask(_CODES, f"{sql} LIMIT 1") == "200 | 3"
    assert ask(_CODES, f"{sql} LIMIT 2").startswith("200 | 3 / ")


@pytest.mark.parametrize(
    ("sql", "corrected"),
    [
        (
            "SELECT name FROM data WHERE price = 1200",
            "SELECT name FROM data WHERE to_number(price) = 1200",
        ),
        (
            "SELECT name FROM data WHERE 1000 <= price"
            " AND price IN (SELECT price FROM data WHERE id <> 2)",
            "SELECT name FROM data WHERE 1000 <= to_number(price)"
            " AND to_number(price) IN (SELECT to_number(price) FROM data WHERE id <> 2)",
        ),
    ],
)
def test_a_word_in_the_column_hides_no_wrong_comparison(ask: Ask, sql: str, corrected: str) -> None:
    """With TBD in the column, 1200 was compared with the text '1,200 €', and nothing was found."""
    table = "id,name,price\n" + "".join(
        f"{number},{row}\n" for number, row in enumerate(_SOME_FREE.splitlines()[1:], 1)
    )

    refused = ask(table, sql)

    assert refused.startswith("Error: SQLite compares")
    assert "to_number(price)" in refused
    assert ask(table, corrected).startswith("Tea / Jar / to_number found no number in 'TBD'")


def test_a_number_written_in_two_ways_is_one_group_and_keeps_the_words(ask: Ask) -> None:
    table = _write("size", "1.0 S 1 1 S 2")

    refused = ask(table, "SELECT size, COUNT(*) FROM data GROUP BY size")
    advice = "COALESCE(to_number(size), size)"

    assert f"Use {advice}, which keeps words such as 'S'" in refused
    by_number = f"SELECT {advice} AS s, COUNT(*) FROM data GROUP BY s"
    assert ask(table, by_number) == "1 | 3 / 2 | 1 / S | 2"
    without_words = "SELECT AVG(COALESCE(to_number(size), 0)) FROM data"
    assert "found no number in 'S'" in ask(table, without_words)


def test_a_quick_question_is_not_refused_because_its_check_is_slow(ask: Ask) -> None:
    """Only 200 rows of the join are read for the answer, but a check reads all of them."""
    table = "id,price\n" + "".join(f'{n},"{n % 97 + 1000:,}.00"\n' for n in range(2_500))
    pairs = 'SELECT data.id, b.id FROM data JOIN "b.csv" b ON to_number(data.price) < b.price'

    answer = ask(table, pairs, b=table)

    assert answer.startswith("0 | 1 / 0 | 2 / 0 | 3 / ")


_IN_LETTERS = "SELECT CAST(size AS TEXT) AS s, COUNT(*) FROM data GROUP BY 1 ORDER BY"


@pytest.mark.parametrize(
    ("table", "sql", "answer"),
    [
        (
            _PLACES,
            "SELECT place, COUNT(*) FROM data GROUP BY 1 ORDER BY 1",
            "1 | 1 / 2 | 1 / 3 | 1 / 4 | 1 / 5 | 1 / 6 | 1 / DNF | 2 / DNS | 1",
        ),
        (
            _SIZES,
            "SELECT size, COUNT(*) FROM data GROUP BY size ORDER BY size",
            "38 | 3 / 40 | 2 / S | 2",
        ),
        (_write("size", "1.5 9 10 S 9"), f"{_IN_LETTERS} 1", "1.5 | 1 / 10 | 1 / 9 | 2 / S | 1"),
        (_write("size", "1.5 9 10 S 9"), f"{_IN_LETTERS} s", "1.5 | 1 / 10 | 1 / 9 | 2 / S | 1"),
        (
            _write("size", "1.5 9 10 9"),
            "SELECT id FROM data ORDER BY to_number(size) DESC, size, id LIMIT 3",
            "3 / 2 / 4",
        ),
        (
            _write("size", "9 10 S 9"),
            "SELECT id FROM data ORDER BY to_number(size) DESC, data.size, id LIMIT 3",
            "2 / 1 / 4 / to_number found no number in 'S', so they weren't counted.",
        ),
    ],
)
def test_an_order_that_misleads_nobody_is_no_mistake(
    ask: Ask, table: str, sql: str, answer: str
) -> None:
    """BB-908: words behind the numbers, the order that the last advice named, and ties."""
    assert ask(table, sql) == answer


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT place FROM data ORDER BY place DESC LIMIT 1",
        "SELECT MAX(place) FROM data",
        "SELECT id, ROW_NUMBER() OVER (ORDER BY place DESC) FROM data",
    ],
)
def test_a_word_is_never_the_highest_number(ask: Ask, sql: str) -> None:
    assert "Use to_number(place)" in ask(_PLACES, sql)
