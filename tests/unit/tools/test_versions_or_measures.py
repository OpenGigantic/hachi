"""BB-1002: rates in pesos were taken for versions of PHP, and unknown was the highest version."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_ADDRESSES = (
    "device,ip\nrouter,192.168.178.1\nprinter,192.168.178.20\nphone,192.168.178.9\n"
    "nas,192.168.178.2\npc,192.168.178.100\n"
)
_STEPS = "Step,Result\n1.1,ok\n1.10,failed\n2.3,ok\n4.12,ok\n5.1,ok\n"
_HOSTS = "host,python\na,3.9.18\nb,3.10.2\nc,n/a\nd,3.11.1\ne,-\nf,3.9.18\n"
_SECONDS = (
    "test,python,node\nsort,2.5,1.12\njson,3.12,1.3\nregex,2.8,2.2\nfib,4.1,1.25\nhttp,3.4,2.1\n"
)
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
        ("iOS", "16.7|16.7.10|16.7.9", "16.7.10"),
        ("OZ", "1.2|1.12|1.1|2.3|1.3|1.9|1.11|2.1|2.2|1.4|1.10", "2.3"),
        ("OZ", "0.10|0.1|0.2", "0.10"),
    ],
)
def test_versions_and_places_keep_their_order(
    ask: Ask, name: str, cells: str, highest: str
) -> None:
    assert ask(_write(name, cells), f"SELECT MAX({name}) FROM data") == highest


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT MIN(Version) FROM data", "3.9"),
        ("SELECT env FROM data ORDER BY Version, env DESC LIMIT 1", "a"),
        ("SELECT env FROM data WHERE Version < '3.10'", "a"),
        ("SELECT env FROM data WHERE Version LIKE '%n/a%'", "c"),
        ("SELECT env FROM data WHERE Version <> '3.9' ORDER BY env", "b / c / d / e / f"),
        ("SELECT env FROM data WHERE Version IN ('n/a', 'unknown')", "c / d"),
        ("SELECT env || ' ' || Version FROM data WHERE env = 'c'", "c n/a"),
    ],
)
def test_words_among_versions_stay_texts(ask: Ask, sql: str, rows: str) -> None:
    """BB-1021: they are above all versions, as letters are above digits."""
    assert ask(_WORDS.format("Version"), sql) == rows


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_ADDRESSES, "SELECT MAX(ip) FROM data", "192.168.178.100"),
        (
            _ADDRESSES,
            "SELECT device FROM data WHERE ip BETWEEN '192.168.178.1' AND '192.168.178.10' "
            "ORDER BY device",
            "nas / phone / router",
        ),
        ("ext,Version\nA,1.100.9\nB,1.100.10\n", "SELECT MIN(Version) FROM data", "1.100.9"),
        (_STEPS, "SELECT Step FROM data WHERE Result = 'failed'", "1.10"),
        (
            "Section,Owner\n1.10,Eva\n0.1,Ann\n1.1,Ben\n1.2,Eva\n",
            "SELECT Section FROM data WHERE Owner = 'Eva' ORDER BY Section",
            "1.2 / 1.10",
        ),
        (_HOSTS, "SELECT host FROM data WHERE python <> '3.9.18' ORDER BY host", "b / c / d / e"),
        (_HOSTS, "SELECT host FROM data WHERE python = 'n/a'", "c"),
        ("board,Firmware MB\nA,4.25\nB,4.5\n", 'SELECT MAX("Firmware MB") FROM data', "4.5"),
        (_SECONDS, "SELECT MIN(node) FROM data", "1.12"),
        (_SECONDS, "SELECT test FROM data WHERE python > 3.2 ORDER BY test", "fib / http"),
    ],
)
def test_the_name_of_a_product_changes_no_cell(ask: Ask, table: str, sql: str, rows: str) -> None:
    """BB-1054: addresses were taken for thousands, and seconds below python for versions."""
    assert ask(table, sql) == rows


def test_a_version_under_a_new_name_needs_quotes(ask: Ask) -> None:
    table = _write("Version", "3.9|3.10|3.12|2.7")
    sql = "WITH t AS (SELECT id, Version AS v FROM data) SELECT id FROM t WHERE v = {}"

    assert "Write it as a text: '3.10'" in ask(table, sql.format("3.10"))
    assert ask(table, sql.format("'3.10'")) == "1"
    inner = "SELECT id FROM (SELECT id, Version AS v FROM data) WHERE v IN (3.9, 3.10)"
    assert "Write it as a text" in ask(table, inner)


def test_a_note_names_only_what_the_file_has(ask: Ask) -> None:
    """BB-1012: the check without unknown wrote another text for it, and the note named that."""
    table = _WORDS.format("version")
    sql = "SELECT ROW_NUMBER() OVER (ORDER BY to_number(version) DESC) FROM data"

    answer = ask(table, sql)

    assert "to_number found no number in 'unknown', so" in answer
