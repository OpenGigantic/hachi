"""BB-1002: rates in pesos were taken for versions of PHP, and unknown was the highest version."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_WORDS = "env,{}\na,3.9\nb,3.10\nc,n/a\nd,unknown\ne,3.11\nf,-\n"


def _write(name: str, cells: str) -> str:
    return f"id,{name}\n" + "".join(f"{n},{cell}\n" for n, cell in enumerate(cells.split("|")))


@pytest.mark.parametrize(
    ("name", "cells", "highest"),
    [
        ("PHP", "55.12|55.3|55.27|55.2", "55.3"),
        ("iOS", "27.1|27.25|27.3|27.11", "27.3"),
        ("Oz", "5.1|5.12|5.2|5", "5.2"),
        ("oz", "12|8.5|8.25|12.5|12.25|8", "12.5"),
        ("step", "5.1|5.12|5.2|5", "5.2"),
        ("node", "2.1|2.12|2.3|2.2", "2.3"),
        ("python", "3.25|3.19|3.3|3.2|3.28", "3.3"),
    ],
)
def test_a_measure_named_like_a_product_stays_a_number(
    ask: Ask, name: str, cells: str, highest: str
) -> None:
    """Close to each other, they looked like 3.9 and 3.10."""
    table = _write(name, cells)

    assert ask(table, f"SELECT MAX({name}) FROM data") == highest
    assert ask(table, f"SELECT {name} FROM data ORDER BY {name} DESC LIMIT 1") == highest
    assert ask(table, f"SELECT COUNT(*) FROM data WHERE {name} = {highest}") == "1"


@pytest.mark.parametrize(
    ("name", "cells", "highest"),
    [
        ("python", "3.9|3.10|3.11", "3.11"),
        ("node", "20.9|18|18.20|20.10", "20.10"),
        ("kernel", "6.6|5.4|4.19|6.12", "6.12"),
        ("macos", "10.9|10.13|10.15|10.14", "10.15"),
        ("iOS", "16.7|16.7.10|16.7.9", "16.7.10"),
        ("OZ", "1.2|1.12|1.1|2.3|1.3|1.9|1.11|2.1|2.2|1.4|1.10", "2.3"),
        ("OZ", "0.10|0.1|0.2", "0.10"),
    ],
)
def test_versions_and_places_keep_their_order(
    ask: Ask, name: str, cells: str, highest: str
) -> None:
    assert ask(_write(name, cells), f"SELECT MAX({name}) FROM data") == highest


@pytest.mark.parametrize("name", ["python", "Version"])
@pytest.mark.parametrize(
    ("question", "rows"),
    [
        ("SELECT MAX({name}) FROM data {where}", "3.11"),
        ("SELECT env FROM data {where} ORDER BY {name} DESC LIMIT 1", "e"),
        ("SELECT env FROM data {where} {and_} {name} >= '3.10'", "b / e"),
    ],
)
def test_a_word_is_no_high_version(ask: Ask, name: str, question: str, rows: str) -> None:
    table = _WORDS.format(name)
    alone = question.format(name=name, where="", and_="WHERE")
    without = question.format(name=name, where=f"WHERE {name} GLOB '*[0-9]*'", and_="AND")

    assert f"Add {name} GLOB '*[0-9]*' to the conditions" in ask(table, alone)
    assert ask(table, without) == rows


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT MIN(Version) FROM data", "3.9"),
        ("SELECT env FROM data WHERE Version < '3.10'", "a"),
        ("SELECT env FROM data WHERE Version = 'unknown'", "d"),
        ("SELECT env FROM data WHERE Version = 'unknown' OR Version >= '3.10'", "b / d / e"),
        ("SELECT COUNT(Version) FROM data", "4"),
        ("SELECT env FROM data WHERE Version IS NULL", "c / f"),
        ("SELECT env FROM data WHERE Version IS NOT NULL ORDER BY Version", "a / b / e / d"),
    ],
)
def test_a_word_that_changes_nothing_is_no_problem(ask: Ask, sql: str, rows: str) -> None:
    """A dash and n/a are gaps, as they are among numbers."""
    assert ask(_WORDS.format("Version"), sql) == rows


def test_the_latest_version_is_above_the_others(ask: Ask) -> None:
    table = _WORDS.replace("unknown", "latest").format("Version")

    assert ask(table, "SELECT MAX(Version) FROM data") == "latest"


@pytest.mark.parametrize("name", ["python", "Version"])
def test_a_version_under_a_new_name_needs_quotes(ask: Ask, name: str) -> None:
    table = _write(name, "3.9|3.10|3.12|2.7")
    sql = f"WITH t AS (SELECT id, {name} AS v FROM data) SELECT id FROM t WHERE v = {{}}"

    assert "Write it as a text: '3.10'" in ask(table, sql.format("3.10"))
    assert ask(table, sql.format("'3.10'")) == "1"
    inner = f"SELECT id FROM (SELECT id, {name} AS v FROM data) WHERE v IN (3.9, 3.10)"
    assert "Write it as a text" in ask(table, inner)


def test_a_note_names_only_what_the_file_has(ask: Ask) -> None:
    """BB-1012: the check without unknown wrote another text for it, and the note named that."""
    table = _WORDS.format("version")
    sql = "SELECT ROW_NUMBER() OVER (ORDER BY to_number(version) DESC) FROM data"

    answer = ask(table, sql)

    assert "to_number found no number in 'unknown', so" in answer
