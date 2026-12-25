"""BB-992: following the advice about spellings left out a column, or the cells without a text."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_GAMES = (
    "date,home,away,winner\n2026-01-03,Arsenal,Chelsea,Arsenal\n2026-01-04,Leeds,Arsenal,ARSENAL\n"
    "2026-01-05,Chelsea,Leeds,\n2026-01-06,Leeds,Chelsea,LEEDS\n"
)
_CITIES = "id,city\n1,Paris\n2,paris\n3,Rome\n4,Berlin\n5,\n"


def test_each_column_of_a_list_is_named(ask: Ask) -> None:
    refused = ask(_GAMES, "SELECT COUNT(*) FROM data WHERE winner IN (home, away)")

    assert "Use LOWER(home), LOWER(away), and LOWER(winner) to take them" in refused
    small = "SELECT COUNT(*) FROM data WHERE LOWER(winner) IN (LOWER(home), LOWER(away))"
    assert ask(_GAMES, small) == "3"


def test_a_column_that_is_only_a_text_is_not_named(ask: Ask) -> None:
    where = "SELECT SUM(CASE WHEN winner = home THEN 1 WHEN 'away' > '' THEN 0 END) FROM data"

    assert "Use LOWER(home) and LOWER(winner) to take them" in ask(_GAMES, where)


def test_a_column_with_other_texts_is_not_named(ask: Ask) -> None:
    table = "id,name,boss,team\n1,Ann,,red\n2,Bo,ANN,blue\n3,Cy,ann,red\n"
    joined = "SELECT b.name, b.team FROM data AS a JOIN data AS b ON b.boss = a.name"

    assert "Use LOWER(name) and LOWER(boss) to take them" in ask(table, joined)


@pytest.mark.parametrize(
    ("text", "advice", "count"),
    [
        ("Paris", "use (city IS NOT 'Paris' AND city IS NOT 'paris').", "3"),
        ("PARIS", "Use (city IS NOT 'Paris' AND city IS NOT 'paris').", "3"),
        ("ROME", "Use city IS NOT 'Rome'.", "4"),
        ("Paris", "use city IS NOT 'Paris' COLLATE BINARY.", "4"),
    ],
)
def test_all_but_one_city_keeps_the_empty_cells(
    ask: Ask, text: str, advice: str, count: str
) -> None:
    question = "SELECT COUNT(*) FROM data WHERE id > 0 AND {}"

    assert advice in ask(_CITIES, question.format(f"city IS NOT '{text}'"))
    assert ask(_CITIES, question.format(advice.partition(" ")[2].rstrip("."))) == count


def test_all_but_one_city_without_the_empty_cells(ask: Ask) -> None:
    refused = ask(_CITIES, "SELECT COUNT(*) FROM data WHERE city <> 'Paris'")

    assert "use city NOT IN ('Paris', 'paris')" in refused
    assert "use city <> 'Paris' COLLATE BINARY" in refused


def test_a_spelling_that_changes_nothing_is_not_mentioned(ask: Ask) -> None:
    others = "SELECT COUNT(*) FROM data WHERE city IS NOT 'Paris' AND id <> 2"

    assert ask(_CITIES, others) == "3"


_YORKS = ["NEW YORK", "NEw York", "NeW York", "New York", "New york", "nEW YORK", "new York"]


@pytest.mark.parametrize(
    ("condition", "advice", "better", "rows"),
    [
        ("= 'new york'", "use city IN ('new york', {})", "IN ('new york', {})", "8"),
        ("<> 'new york'", "use city NOT IN ('new york', {})", "NOT IN ('new york', {})", "1"),
        ("IN ('new york')", "add {} to the list", "IN ('new york', {})", "8"),
        ("= 'NEW york'", "Use city IN ({}, 'new york')", "IN ({}, 'new york')", "8"),
    ],
)
def test_advice_has_every_spelling(
    ask: Ask, condition: str, advice: str, better: str, rows: str
) -> None:
    """BB-1007: it had six of them, so the question was refused again for the others."""
    table = "city,n\n" + "".join(f"{city},1\n" for city in [*_YORKS, "new york", "Rome"])
    sql = "SELECT COUNT(*) FROM data WHERE city "
    listed = ", ".join(f"'{city}'" for city in _YORKS)

    assert advice.format(listed) in ask(table, sql + condition)
    assert ask(table, sql + better.format(listed)) == rows


@pytest.mark.parametrize("small", ["LOWER(Von)", 'UPPER("Von")', "lower( d.Von )"])
def test_a_column_in_small_letters_is_not_blamed(ask: Ask, small: str) -> None:
    """BB-1009: the advice was to use LOWER(Von), which the question already had."""
    trips = "Name,Von,Nach,km\nAnn,Ulm,Bonn,30\nBen,ULM,Bonn,31\nCid,Ulm,bonn,30\nDan,Bonn,Ulm,29\n"
    sql = f"SELECT SUM(km) FROM data d GROUP BY {small}, {{}} ORDER BY 1"

    assert "Use LOWER(Nach) to take them for the same" in ask(trips, sql.format("Nach"))
    assert ask(trips, sql.format("LOWER(Nach)")) == "29 / 91"


@pytest.mark.parametrize(
    ("sql", "better", "row"),
    [
        (
            "SUM(CASE winner WHEN home THEN 1 WHEN away THEN 100 END)",
            "SUM(CASE LOWER(winner) WHEN LOWER(home) THEN 1 WHEN LOWER(away) THEN 100 END)",
            "101",
        ),
        ("SUM(winner IN (home, away))", "SUM(LOWER(winner) IN (LOWER(home), LOWER(away)))", "2"),
        (
            'SUM(d.winner NOT IN (d.home, d."away"))',
            "SUM(LOWER(winner) NOT IN (LOWER(home), LOWER(away)))",
            "0",
        ),
    ],
)
def test_advice_names_each_compared_column(ask: Ask, sql: str, better: str, row: str) -> None:
    """BB-1011: without LOWER around away, LOWER(winner) isn't the same as Zug."""
    games = "home,away,winner\nBern,Zug,BERN\nThun,Zug,Zug\n"

    advice = ask(games, f"SELECT {sql} FROM data d")

    assert all(f"LOWER({name})" in advice for name in ("home", "away", "winner"))
    assert ask(games, f"SELECT {better} FROM data") == row
