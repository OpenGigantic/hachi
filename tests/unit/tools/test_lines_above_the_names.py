"""BB-971: a title or an account number above the names of the columns was taken for the names."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.core.storage import CheckpointManager
from hachi.tools.file_query import register_file_query

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    Query = Callable[[str, str], str]

_BANK = (
    '"Kontonummer:";"DE12 / Girokonto";\n"Von:";"01.03.2026";\n"Bis:";"31.03.2026";\n'
    '"Kontostand vom 31.03.2026:";"1.234,56 EUR";\n\n'
    '"Buchungstag";"Empfänger";"Betrag (EUR)"\n"02.03.2026";"REWE";"-45,20"\n'
    '"05.03.2026";"Gehalt";"2.500,00"\n"09.03.2026";"Miete";"-900,00"\n'
)
_ING = (
    "Umsatzanzeige;Datei erstellt am: 01.03.2026 10:00\n\nIBAN;DE12 3456\nBank;ING\n"
    "Saldo;1.234,56;EUR\n\nSortierung;Datum absteigend\n\n"
    "Buchung;Auftraggeber;Zweck;Betrag;W\n27.02.2026;Shop;Kauf;-5,00;EUR\n"
    "26.02.2026;Firma;Lohn;1.000,00;EUR\n"
)


@pytest.fixture
def query(tmp_path: Path) -> Query:
    tmp_path = tmp_path.resolve()
    rules = tmp_path / "permissions.og"
    rules.write_text(generate_permissions_og("guided", custom_paths=[str(tmp_path)]))
    registry = ToolRegistry()
    register_file_query(registry, PermissionGate(rules), CheckpointManager(tmp_path / "undo"))

    def _query(name: str, sql: str) -> str:
        path = str(tmp_path / name)
        call = ToolCall(id="1", name="query_file", input={"path": path, "sql": sql})
        return str(registry.execute(call))

    return _query


@pytest.mark.parametrize(
    ("text", "sql", "answer"),
    [
        pytest.param(_BANK, 'SUM(to_number("Betrag (EUR)"))', "1554.8", id="bank"),
        pytest.param(_ING, "SUM(to_number(Betrag))", "995", id="wide names below labels"),
        pytest.param("sep=;\nDay;Sum\nMon;5\nTue;6\n", "SUM(Sum)", "11", id="separator"),
        pytest.param("sep=;\r\nName;City\r\nAnn;Rome\r\n", "MIN(Name)", "Ann", id="words"),
        pytest.param("\ufeffsep=,\nDay,Sum\nMon,5\nTue,6\n", "SUM(Sum)", "11", id="mark"),
        pytest.param("Sales\nDay,Sum\nMon,5\nTue,6\n", "SUM(Sum)", "11", id="title"),
        pytest.param("Sales,\n,\nDay,Sum\nMon,5\nTue,6\n", "SUM(Sum)", "11", id="full rows"),
        pytest.param("# by x\n# 2026\nDay,Sum\nMon,5\nTue,6\n", "SUM(Sum)", "11", id="comments"),
        pytest.param("Konto;12\nA;B;C\nx;y;1\nx;y;2\n", "SUM(C)", "3", id="label and value"),
        pytest.param("By year\nTown,2024,2025\nX,1,2\nY,3,4\n", 'SUM("2025")', "6", id="years"),
        pytest.param("By year\n,2024,2025\nX,1,2\nY,3,4\n", 'SUM("2024")', "4", id="no first name"),
        pytest.param(
            "Umsätze, März 2026\n\nTag;Betrag\nMo;-45,20\nDi;2.500,00\n",
            "SUM(to_number(Betrag))",
            "2454.8",
            id="other separator in the title",
        ),
    ],
)
def test_the_lines_above_the_names_are_no_rows(
    query: Query, tmp_path: Path, text: str, sql: str, answer: str
) -> None:
    """Hachi said that there is no such column, or counted the names as a row."""
    (tmp_path / "data.csv").write_text(text, encoding="utf-8")

    found = query("data.csv", f"SELECT {sql} AS found FROM data")

    assert f"\nfound\n{answer}\n" in found


def test_the_answer_shows_what_is_above_the_names(query: Query, tmp_path: Path) -> None:
    (tmp_path / "data.csv").write_text(_BANK, encoding="utf-8")

    found = query("data.csv", "SELECT COUNT(*) FROM data")

    head = '"Kontonummer:";"DE12 / Girokonto";'
    assert f"data has 3 rows below {head!r} and 3 more above the names: " in found
    above = query("data.csv", "SELECT text FROM lines WHERE text LIKE '%Kontostand%'")
    assert '"Kontostand vom 31.03.2026:";"1.234,56 EUR"' in above


def test_a_title_in_a_workbook_is_no_name(query: Query, tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    for row in (("Stock, north",), (), ("item", "price"), ("tea", 5), ("milk", 6)):
        workbook.active.append(row)
    workbook.save(tmp_path / "shop.xlsx")

    found = query("shop.xlsx", "SELECT SUM(price) AS found FROM data")

    assert "\nfound\n11\n" in found


@pytest.mark.parametrize(
    ("text", "names"),
    [
        pytest.param("name,city\nAnn,Rome,5\nBo,Lima,7\nCy,Oslo,9\n", "name", id="narrow names"),
        pytest.param("name\nAnn,5\nBo,7\nCy,9\n", "name", id="one name"),
        pytest.param("name\nAnn,?\nBo,7\nCy,9\n", "name", id="open value"),
        pytest.param(",2024,2025\nNorth,1,2\nSouth,3,4\n", "column_1", id="no first name"),
        pytest.param(
            "Region,2024,,2025,\n,Q1,Q2,Q1,Q2\nNorth,1,2,3,4\nSouth,5,6,7,8\n",
            "Region",
            id="two rows of names",
        ),
        pytest.param("Ann,5\nBo,7\nCy,9\n", "column_1", id="no names"),
        pytest.param("Team A\n\nAnn,5\nBo,6\n\nTeam B\n\nCy,7\n", '"Team A"', id="groups"),
        pytest.param("Fruits,\napple,5\npear,6\nRoots,\nleek,7\n", "Fruits", id="group rows"),
        pytest.param("Comment\nGood, but slow\nBad, too late\nfine\n", "Comment", id="texts"),
    ],
)
def test_names_that_are_narrower_than_the_rows_stay(
    query: Query, tmp_path: Path, text: str, names: str
) -> None:
    (tmp_path / "data.csv").write_text(text, encoding="utf-8")

    found = query("data.csv", "SELECT * FROM data")

    assert re.search(rf"\ndata has \d rows: {re.escape(names)}[,\n]", found)


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        pytest.param(
            "milk,2\neggs,12\nflour,some,organic\nbread,1\nbutter,3\ncheese,2\n",
            "6 | 20",
            id="list",
        ),
        pytest.param(
            "Name,Betrag\nAnn,12\nBob,15\n\nCarl,offen,ruft an\nDan,17\nEve,18\nFay,20\n",
            "6 | 82",
            id="remark below an empty line",
        ),
        pytest.param(
            "id;Name;Preis;Notiz\n1;Kaffee;4,50;bio\n2;Tee;3,20\n3;Milch;1,10;frisch\n4;Brot;2,90\n",
            "4 | 11.7",
            id="decimal commas",
        ),
        pytest.param(
            "Name|Pay\nAnn|$1,200|bonus\nBob|$1,300\nCid|$1,250\nDan|$2,100\n",
            "4 | 5850",
            id="commas between thousands",
        ),
    ],
)
def test_one_wide_row_gives_no_names(query: Query, tmp_path: Path, text: str, answer: str) -> None:
    """BB-987: the rows above it were left out, and a comma in a price divided the columns."""
    (tmp_path / "data.csv").write_text(text, encoding="utf-8")
    amounts = next((name for name in ("Betrag", "Preis", "Pay") if name in text), "column_2")

    found = query("data.csv", f"SELECT COUNT(*), SUM(to_number({amounts})) FROM data")

    assert f"\n{answer}\n" in found


def test_an_empty_last_cell_counts_below_the_names(query: Query, tmp_path: Path) -> None:
    (tmp_path / "data.csv").write_text(
        "Owner:|Ann Lee\n\nItem|Amount|Points\n"
        "Bolt|724.49|\nNut|158.30|216\nPin|501.39|294\nCap|352.01|\n"
    )

    assert "data has 4 rows below 'Owner:|Ann Lee'" in query("data.csv", "SELECT * FROM data")
