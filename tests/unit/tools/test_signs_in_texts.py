"""BB-962, BB-963, and BB-964: texts in which a sign or a capital letter has a meaning."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]


def _write(name: str, cells: str) -> str:
    return f"id;{name}\n" + "".join(f"{n};{cell}\n" for n, cell in enumerate(cells.split("|"), 1))


@pytest.mark.parametrize(
    ("name", "cells", "asked"),
    [
        ("Blood", "O+|A-|B+", "O-"),
        ("Grade", "A|A-|B+", "A+"),
        ("Language", "C|C#|Go", "C++"),
        ("Rating", "AA|AA-|BBB", "AA+"),
        ("Level", "1|2|B|EG", "-1"),
        ("Room", "1.12|11.2|B-3", "112"),
        ("Batch", "2-12|1-12|x", "21-2"),
        ("नाम", "रमा|राम", "रोमी"),
        ("商品", "かき|ハム", "かぎ"),
    ],
)
def test_a_sign_is_not_left_out_of_a_text(ask: Ask, name: str, cells: str, asked: str) -> None:
    """The blood group O- was refused with the advice to use O+."""
    table = _write(name, cells)

    assert ask(table, f"SELECT COUNT(*) FROM data WHERE \"{name}\" = '{asked}'") == "0"


@pytest.mark.parametrize(
    ("cells", "asked", "meant"),
    [
        ("Kredit-Karte|Bar", "Kreditkarte", "Kredit-Karte"),
        ("Genève|Bern", "Geneve", "Genève"),
        ("030 1234567|0171 5551234", "0301234567", "030 1234567"),
        ("DE44 5001 0517|DE12 5001 0000", "DE4450010517", "DE44 5001 0517"),
        ("B-12|A-1", "B12", "B-12"),
        ("18–24|25–34", "18-24", "18–24"),
        ("2023/24|2024/25", "2023-24", "2023/24"),
        ("Köln - Bonn|Bern", "Köln-Bonn", "Köln - Bonn"),
        ("Kabel 2.5 mm|Kabel 1.5 mm", "Kabel 2,5 mm", "Kabel 2.5 mm"),
        ("Team #1|Team #2", "Team 1", "Team #1"),
        ("O−|O+|A−", "O-", "O−"),
    ],
)
def test_a_text_without_its_hyphen_is_found(ask: Ask, cells: str, asked: str, meant: str) -> None:
    table = _write("name", cells)
    count = f"SELECT COUNT(*) FROM data WHERE name = '{asked}'"

    assert f"Use name = '{meant}'" in ask(table, count)
    assert ask(table, count.replace(asked, meant)) == "1"
    assert ask(table, f"{count} COLLATE BINARY") == "0"


def test_all_dashes_are_named(ask: Ask) -> None:
    """Of two spellings, the advice named one, and the other was left out of the count."""
    table = _write("route", "Berlin - Hamburg|Berlin \u2013 Hamburg|Berlin - Hamburg|Bern")
    refused = ask(table, "SELECT COUNT(*) FROM data WHERE route = 'Berlin-Hamburg'")

    assert "Use route IN ('Berlin - Hamburg', 'Berlin \u2013 Hamburg')" in refused


@pytest.mark.parametrize(
    ("condition", "better", "count"),
    [
        (
            "status NOT IN ('done', 'in progress')",
            "status NOT IN ('done', 'In Progress', 'in-progress')",
            "1",
        ),
        ("status IN ('done', 'OPEN')", "status IN ('done', 'open')", "2"),
    ],
)
def test_the_advice_keeps_the_rest_of_a_list(
    ask: Ask, condition: str, better: str, count: str
) -> None:
    """For NOT IN, it was to use IN, and without 'done'."""
    table = _write("status", "done|In Progress|in-progress|open")
    refused = ask(table, f"SELECT COUNT(*) FROM data WHERE {condition}")
    asked, meant = (set(text.split("(")[1][:-1].split(", ")) for text in (condition, better))

    assert f"Write {', '.join(sorted(meant - asked))} in the list" in refused
    assert ask(table, f"SELECT COUNT(*) FROM data WHERE {better}") == count


@pytest.mark.parametrize(
    ("condition", "advice", "all_of_them", "only"),
    [
        ("<> 'Rome'", "use city NOT IN ('Rome', 'ROME')", "1", "3"),
        ("= 'Rome'", "use city IN ('Rome', 'ROME')", "3", "1"),
        ("NOT IN ('Rome', 'Oslo')", "add 'ROME' to the list", "1", "3"),
    ],
)
def test_the_advice_for_a_second_spelling_fits_the_question(
    ask: Ask, condition: str, advice: str, all_of_them: str, only: str
) -> None:
    """For all cities but Rome, it was to use city IN ('Rome', 'ROME')."""
    table, count = _write("city", "Rome|ROME|ROME|Bern"), "SELECT COUNT(*) FROM data WHERE city "
    refused = ask(table, count + condition)
    better = advice.partition(" city ")[2] or "NOT IN ('Rome', 'Oslo', 'ROME')"

    assert f"For all of them, {advice}." in refused
    assert ask(table, count + better) == all_of_them
    assert ask(table, count + condition.replace("'Rome'", "'Rome' COLLATE BINARY")) == only


def test_the_advice_for_all_but_one_says_so(ask: Ask) -> None:
    """It was to use city = 'Rome', which is the opposite."""
    refused = ask(_write("city", "Rome|Bern"), "SELECT COUNT(*) FROM data WHERE city <> 'rome'")

    assert "Use city <> 'Rome'." in refused


@pytest.mark.parametrize(
    ("condition", "count"),
    [
        ("UPPER(SUBSTR(name, 1, 1)) || LOWER(SUBSTR(name, 2)) = 'Open'", "3"),
        ("UPPER(SUBSTR(name, 1, 1)) || LOWER(SUBSTR(name, 2)) IN ('Open', 'Done')", "4"),
        ("'A-' || LOWER(name) = 'A-open'", "3"),
    ],
)
def test_a_text_that_is_put_together_has_both_sizes(ask: Ask, condition: str, count: str) -> None:
    """The check said that LOWER never gives 'Open', which is only true for LOWER alone."""
    table = _write("name", "open|OPEN|Open|done")

    assert ask(table, f"SELECT COUNT(*) FROM data WHERE {condition}") == count


@pytest.mark.parametrize("shown", ["name || LOWER(dept)", "UPPER(name) || dept", "dept"])
def test_lower_alone_never_gives_a_capital_letter(ask: Ask, shown: str) -> None:
    """With a text put together at another place, the question found nothing without a word."""
    table = "name;dept;status\nAnn;IT;Open\nBo;HR;open\n"
    refused = ask(table, f"SELECT {shown} FROM data WHERE LOWER(status) = 'Open'")

    assert "Write 'open'" in refused


@pytest.mark.parametrize(
    ("condition", "rows"),
    [
        ("name LIKE 'ΘΕΣ%'", "1,2"),
        ("name LIKE '%σσ%'", "1,2"),
        ("name LIKE '%ΑΣ'", "3"),
        ("name LIKE '%STRASSE%'", "5"),
        ("name LIKE '%straße%'", "4,5"),
        ("UPPER(name) LIKE '%STRASSE%'", "4,5"),
        ("UPPER(name) LIKE '%STRAßE%'", "4,5"),
        ("UPPER(name) LIKE '%straße%'", "4,5"),
        ("name LIKE 'Masse'", ""),
        ("name LIKE 'Ma_e'", "6"),
        ("name LIKE '%ß%'", "4,6"),
        ("name NOT LIKE '%ß%'", "1,2,3,5"),
        ("UPPER(name) LIKE '%ß%'", ""),
    ],
)
def test_a_pattern_finds_sigma_and_sharp_s(ask: Ask, condition: str, rows: str) -> None:
    """A pattern in capitals ended in the small sigma that only stands at the end of a word."""
    table = _write("name", "Θεσσαλονίκη|ΘΕΣΣΑΛΟΝΙΚΗ|ΑΘΗΝΑΣ|Hauptstraße 5|WEGSTRASSE 7|Maße")

    assert ask(table, f"SELECT group_concat(id) FROM data WHERE {condition}") == rows


_SURVEY = "Region,Smoker,Vaccinated\nNorth,yes,Yes\nNorth,no,Yes\nSouth,yes,No\nSouth,no,Yes\n"
_SHIRTS = "Sex,Size,Team\nm,M,red\nf,M,red\nm,L,blue\nm,M,blue\n"


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (
            _SURVEY,
            "SELECT Region, COUNT(*) FROM data WHERE Smoker = 'no' AND Vaccinated = 'Yes' "
            "GROUP BY Region",
            "North | 1 / South | 1",
        ),
        (
            _SURVEY,
            "SELECT Region, SUM(CASE WHEN Vaccinated = 'Yes' THEN 1 ELSE 0 END) FROM data "
            "WHERE Smoker = 'yes' GROUP BY Region",
            "North | 1 / South | 0",
        ),
        (
            _SHIRTS,
            "SELECT Sex, COUNT(*) FROM data WHERE Size = 'M' GROUP BY Sex",
            "f | 1 / m | 2",
        ),
        (
            _SHIRTS,
            "SELECT a.Sex, COUNT(*) FROM data AS a JOIN (SELECT DISTINCT Team FROM data) AS b "
            "ON a.Team = b.Team WHERE a.Size = 'M' GROUP BY a.Sex",
            "f | 1 / m | 2",
        ),
    ],
)
def test_two_columns_can_have_their_own_spelling(ask: Ask, table: str, sql: str, rows: str) -> None:
    """An m for the sex and an M for the size aren't two spellings of one text."""
    assert ask(table, sql) == rows


def test_two_columns_that_are_compared_have_the_same_one(ask: Ask) -> None:
    table = "id,name,boss\n1,Ann,\n2,Bo,ANN\n3,Cy,ann\n"
    refused = ask(table, "SELECT b.name FROM data AS a JOIN data AS b ON b.boss = a.name")

    assert "have the same text in several spellings" in refused


_GAMES = "home,away,winner\nBern,Basel,BERN\nBern,Zug,Zug\nZug,Bern,Zug\nBasel,Bern,\n"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT home, SUM({winner} = {home}) FROM data GROUP BY home", "Basel |  / Bern | 1"),
        ("SELECT COUNT(*) FROM data WHERE {winner} = {home}", "2"),
        ("SELECT COUNT(*) FROM data d WHERE {home} <> d.{winner}", "1"),
        ("SELECT COUNT(*) FROM data WHERE {winner} IN ({home}, {away})", "3"),
        ("SELECT SUM(CASE WHEN {home} = {winner} THEN 1 END) FROM data", "2"),
    ],
)
def test_two_columns_side_by_side_are_compared(ask: Ask, sql: str, rows: str) -> None:
    """Bern had won no game at home, because the winner is written BERN."""
    names = ("home", "away", "winner")
    exact, small = ({name: form.format(name) for name in names} for form in ("{}", "LOWER({})"))

    refused = ask(_GAMES, sql.format(**exact))

    assert "have the same text in several spellings" in refused
    is_a_list = "{away}" in sql
    asked = "LOWER(home), LOWER(away), and LOWER(winner)" if is_a_list else ""
    assert f"Use {asked or 'LOWER(home) and LOWER(winner)'} to take" in refused
    if "d." not in sql:
        assert ask(_GAMES, sql.format(**small)).startswith(rows)


def test_units_with_capital_letters_have_a_way_to_stay_apart(ask: Ask) -> None:
    table = "unit,value\nMW,1\nmW,5\nMW,3\n"

    assert "as in mW and MW" in ask(table, "SELECT unit, SUM(value) FROM data GROUP BY unit")
    apart = "SELECT unit, SUM(value) FROM data GROUP BY unit COLLATE BINARY"
    assert ask(table, apart) == "MW | 4 / mW | 5"
