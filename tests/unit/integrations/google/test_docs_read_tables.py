"""BB-1504: google_read_doc returns the text inside tables."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from hachi.integrations.google.docs import DocsService


def _para(text: str) -> dict[str, Any]:
    return {"paragraph": {"elements": [{"textRun": {"content": text}}]}}


def _table(*rows: list[list[dict[str, Any]]]) -> dict[str, Any]:
    return {"table": {"tableRows": [{"tableCells": [{"content": c} for c in r]} for r in rows]}}


def _read(*content: dict[str, Any]) -> str:
    client = MagicMock()
    client.get.return_value = {"body": {"content": list(content)}}
    return DocsService(client=client).read_doc("d1")


def test_table_cells_are_read_in_order() -> None:
    rows = [["Item", "Price"], ["Tea\nwith milk", "40"], ["", "Total"]]
    table = _table(*([[_para(f"{cell}\n")] for cell in row] for row in rows))

    result = _read(_para("Budget\n"), table, _para("End\n"))

    assert "Budget\nItem | Price\nTea with milk | 40\n | Total\nEnd\n" in result


def test_a_table_in_a_cell_stays_on_the_line_of_its_row() -> None:
    inner = _table([[_para("a\n")], [_para("b\n")]])

    assert "Outer a | b | last\n" in _read(_table([[_para("Outer\n"), inner], [_para("last\n")]]))


def test_a_table_of_contents_is_read() -> None:
    contents = {"tableOfContents": {"content": [_para("Goals\n"), _para("Budget\n")]}}

    assert "Goals\nBudget\nIntro\n" in _read(contents, _para("Intro\n"))
