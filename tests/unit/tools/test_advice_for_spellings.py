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
