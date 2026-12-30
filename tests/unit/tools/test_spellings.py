"""Texts that a file writes in several ways, and letters outside of A to Z."""

from __future__ import annotations

import random
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

import pytest

from hachi.tools._text_functions import add_text_functions

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_CITIES = "city,n\nKÖLN,1\nKöln,2\nköln,4\nМосква,8\nМОСКВА,16\nSão Paulo,32\nİzmir,64\n"
_SALES = "city,n\nParis,30\nparis,40\nRome,50\nLima,5\n"
_VANS = "van,driver\nVolvo V70,Ann\nTransit,Bo\nVOLVO V70,Cy\n"
_KEEPERS = "keeper,town\nann,Rome\nBo,Lima\n"


@pytest.mark.parametrize(
    ("condition", "total"),
    [
        ("LOWER(city) = 'köln'", "7"),
        ("UPPER(city) = 'KÖLN'", "7"),
        ("city LIKE 'köln'", "7"),
        ("city LIKE '%ОСКВ_'", "24"),
        ("city NOT LIKE 'k%'", "120"),
        ("city = 'köln' COLLATE NOCASE", "7"),
        ("LOWER(city) = 'são paulo'", "32"),
        ("LOWER(city) = 'izmir'", "64"),
        ("city LIKE 's!ão%' ESCAPE '!'", "32"),
    ],
)
def test_letters_outside_a_to_z_have_two_sizes(ask: Ask, condition: str, total: str) -> None:
    """BB-952: LOWER(city) = 'köln' found Köln and köln, but not KÖLN."""
    assert ask(_CITIES, f"SELECT SUM(n) FROM data WHERE {condition}") == total


def test_like_finds_what_it_finds_in_sqlite() -> None:
    """The function for other letters agrees with SQLite's own one on the letters that both know."""
    draw = random.Random(5)
    with closing(sqlite3.connect(":memory:")) as own, closing(sqlite3.connect(":memory:")) as ours:
        add_text_functions(ours, is_ascii=False)
        for _ in range(4_000):
            text = "".join(draw.choices("abAB.%_\n", k=draw.randrange(9)))
            like = "".join(draw.choices("abAB.%%_!", k=draw.randrange(7)))
            is_legal = not like.replace("!!", "").endswith("!")
            for sql, values in (
                ("SELECT ? LIKE ?", (text, like)),
                ("SELECT ? LIKE ? ESCAPE '!'", (text, like)),
            ):
                if is_legal or "ESCAPE" not in sql:
                    assert (
                        ours.execute(sql, values).fetchone() == own.execute(sql, values).fetchone()
                    )


@pytest.mark.parametrize(
    ("sql", "advice"),
    [
        ("SELECT SUM(n) FROM data WHERE city = 'PARIS'", "Use city IN ('Paris', 'paris')"),
        ("SELECT SUM(n) FROM data WHERE city = 'rome'", "Use city = 'Rome'"),
        ("SELECT SUM(n) FROM data WHERE city IN ('Lima', 'ROME')", "but there is 'Rome'"),
        ("SELECT SUM(n) FROM data WHERE 'rome' = city", "but there is 'Rome'"),
        ("SELECT SUM(n) FROM data WHERE city <> 'rome'", "but there is 'Rome'"),
        ("SELECT SUM(CASE city WHEN 'rome' THEN n END) FROM data", "but there is 'Rome'"),
        ("SELECT SUM(n) FROM data WHERE city = 'Paris'", "city IN ('Paris', 'paris')"),
        ("SELECT SUM(n) FROM data WHERE city != 'Paris'", "city also has 'paris'"),
        ("SELECT SUM(n) FROM data WHERE LOWER(city) = 'Rome'", "Write 'rome'"),
        ("SELECT SUM(n) FROM data WHERE UPPER(city) IN ('Rome')", "Write 'ROME'"),
    ],
)
def test_a_text_in_another_spelling_is_not_missed(ask: Ask, sql: str, advice: str) -> None:
    """BB-953: there were no sales in rome, because the file writes Rome."""
    refused = ask(_SALES, sql)

    assert refused.startswith("Error: ")
    assert advice in refused


def test_an_accent_that_is_left_out_is_named(ask: Ask) -> None:
    refused = ask(_CITIES, "SELECT SUM(n) FROM data WHERE city = 'Sao Paulo'")

    assert "No cell of city is 'Sao Paulo', but there is 'São Paulo'" in refused


@pytest.mark.parametrize(
    ("condition", "total"),
    [
        ("city IN ('Paris', 'paris')", "70"),
        ("city NOT IN ('Paris', 'paris')", "55"),
        ("city = 'Paris' COLLATE BINARY", "30"),
        ("LOWER(city) = 'paris'", "70"),
        ("city LIKE 'paris'", "70"),
        ("city = 'Rome'", "50"),
        ("city = 'Oslo'", ""),
        ("city <> 'rome' AND n < 45", "75"),
        ("n = '5'", "5"),
    ],
)
def test_what_a_question_spells_out_is_answered(ask: Ask, condition: str, total: str) -> None:
    assert ask(_SALES, f"SELECT SUM(n) FROM data WHERE {condition}").strip() == total


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT city FROM data GROUP BY city ORDER BY SUM(n) DESC LIMIT 1",
        "SELECT COUNT(DISTINCT city) FROM data",
        "SELECT city, SUM(n) OVER (PARTITION BY city) FROM data",
    ],
)
def test_two_spellings_are_not_two_cities(ask: Ask, sql: str) -> None:
    """BB-954: the best city was Rome with 50, although Paris had 30 and 40."""
    refused = ask(_SALES, sql)

    assert "such as 'Paris' and 'paris'" in refused
    assert "Use LOWER(city)" in refused


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT LOWER(city) FROM data GROUP BY 1 ORDER BY SUM(n) DESC LIMIT 1", "paris"),
        ("SELECT city FROM data GROUP BY city COLLATE BINARY ORDER BY SUM(n) DESC LIMIT 1", "Rome"),
        ("SELECT COUNT(DISTINCT LOWER(city)) FROM data", "3"),
        ("SELECT COUNT(DISTINCT n) FROM data WHERE city IN ('Paris', 'paris')", "2"),
        ("SELECT city FROM data ORDER BY n DESC LIMIT 1", "Rome"),
    ],
)
def test_groups_that_say_what_they_mean_are_answered(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_SALES, sql) == rows


def test_a_join_finds_a_name_in_another_spelling(ask: Ask) -> None:
    join = 'SELECT driver, town FROM data JOIN "keepers.csv" ON {} = {} ORDER BY driver'
    refused = ask(_VANS, join.format("driver", "keeper"), keepers=_KEEPERS)

    assert "such as 'Ann' and 'ann'" in refused
    rows = ask(_VANS, join.format("LOWER(driver)", "LOWER(keeper)"), keepers=_KEEPERS)
    assert rows == "Ann | Rome / Bo | Lima"


@pytest.mark.parametrize(
    ("condition", "rows"),
    [("city >= 'paris'", "2"), ("city <= 'PARIS'", "1 / 3"), ("NOT city >= 'paris'", "1 / 3")],
)
def test_a_text_as_a_limit_has_no_other_spellings(
    ask: Ask, caplog: pytest.LogCaptureFixture, condition: str, rows: str
) -> None:
    """BB-1010: the check read >= as =, so SQLite couldn't read what it asked."""
    table = "id,city\n1,PARIS\n2,paris\n3,Berlin\n"

    assert ask(table, f"SELECT id FROM data WHERE {condition}") == rows
    assert not caplog.records


def test_a_capital_letter_as_a_limit_for_small_ones_is_found(ask: Ask) -> None:
    sql = "SELECT id FROM data WHERE LOWER(city) >= 'M'"

    assert "Write 'm'" in ask("id,city\n1,PARIS\n2,paris\n3,Berlin\n", sql)
