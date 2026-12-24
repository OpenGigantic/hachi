"""BB-793: rows go from one file to another without the model writing them again."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.core.storage import CheckpointManager
from hachi.tools.file_query import register_file_query
from hachi.tools.os_tools import register_os_tools

_SALES = "date,customer,amount\n2026-10-01,Ann,120.00\n2026-10-02,Bo,80.50\n2026-10-03,Ann,30\n"


class _Desk:
    """A folder that Hachi may use, one that it may not, and its file tools."""

    def __init__(self, root: Path, tier: str = "guided") -> None:
        self.folder = root / "open"
        self.closed = root / "closed"
        self.folder.mkdir()
        self.closed.mkdir()
        rules = root / "permissions.og"
        rules.write_text(generate_permissions_og(tier, custom_paths=[str(self.folder)]), "utf-8")
        gate = PermissionGate(rules)
        checkpoints = CheckpointManager(root / "checkpoints")
        self._registry = ToolRegistry()
        register_os_tools(self._registry, gate, checkpoints)
        register_file_query(self._registry, gate, checkpoints)

    def put(self, name: str, content: str | bytes) -> Path:
        file = self.folder / name
        file.write_bytes(content.encode() if isinstance(content, str) else content)
        return file

    def call(self, tool: str, **arguments: object) -> str:
        return str(self._registry.execute(ToolCall(id="1", name=tool, input=arguments)))

    def save(self, source: Path, sql: str, target: Path) -> str:
        return self.call("save_query_result", path=str(source), sql=sql, save_as=str(target))


@pytest.fixture
def desk(tmp_path: Path) -> _Desk:
    return _Desk(tmp_path)


def test_the_rows_of_one_customer_become_a_file_with_the_same_figures(desk: _Desk) -> None:
    source = desk.put("sales.csv", _SALES)
    target = desk.folder / "new" / "ann.csv"

    answer = desk.save(source, "SELECT * FROM data WHERE customer = 'Ann'", target)

    assert answer == f"Saved 2 rows below their column names in '{target}'."
    assert target.read_text("utf-8") == (
        "date,customer,amount\n2026-10-01,Ann,120.00\n2026-10-03,Ann,30\n"
    )
    assert source.read_text("utf-8") == _SALES


def test_more_rows_than_an_answer_can_show_are_all_saved(desk: _Desk) -> None:
    source = desk.put("n.csv", "name,n\n" + "".join(f"r{n},{n}\n" for n in range(5_000)))
    target = desk.folder / "sorted.csv"

    desk.save(source, "SELECT * FROM data ORDER BY n DESC", target)

    lines = target.read_text("utf-8").splitlines()
    assert lines[:2] == ["name,n", "r4999,4999"]
    assert len(lines) == 5_001


def test_a_list_is_sorted_in_its_own_file_and_can_be_put_back(desk: _Desk) -> None:
    names = desk.put("names.txt", "Kim\nAnn, Dr.\nKim\n")

    answer = desk.save(names, "SELECT text FROM lines ORDER BY text", names)

    assert answer == f"Saved 3 lines in '{names}'."
    assert names.read_text("utf-8") == "Ann, Dr.\nKim\nKim\n"
    assert "Restored" in desk.call("rollback_changes")
    assert names.read_text("utf-8") == "Kim\nAnn, Dr.\nKim\n"


def test_whole_lines_of_a_table_stay_as_they_are(desk: _Desk) -> None:
    source = desk.put("sales.csv", 'item,n\n"a, b",1\nc,2\n"a, b",1\n')
    sql = "SELECT text FROM lines GROUP BY text ORDER BY MIN(number)"

    answer = desk.save(source, sql, source)

    assert answer == f"Saved 3 lines in '{source}'."
    assert source.read_text("utf-8") == 'item,n\n"a, b",1\nc,2\n'


@pytest.mark.parametrize("name", ["", "\ufeff"], ids=["plain", "with a mark for Excel"])
def test_the_separator_and_the_line_ends_stay(desk: _Desk, name: str) -> None:
    source = desk.put("s.csv", f"{name}Stadt;n\r\nKöln;1,5\r\nBonn;2\r\n")

    desk.save(source, "SELECT * FROM data ORDER BY Stadt", source)

    assert source.read_bytes() == f"{name}Stadt;n\r\nBonn;2\r\nKöln;1,5\r\n".encode()


def test_a_missing_value_and_a_table_without_names_stay(desk: _Desk) -> None:
    source = desk.put("t.csv", "7,n/a\n12.50,3\n1,n/a\n")

    desk.save(source, "SELECT * FROM data ORDER BY column_1", source)

    assert source.read_text("utf-8") == "1,n/a\n7,n/a\n12.50,3\n"


def test_figures_that_are_calculated_have_the_names_of_the_question(desk: _Desk) -> None:
    source = desk.put("sales.csv", _SALES)
    target = desk.folder / "totals.tsv"
    sql = "SELECT customer, SUM(amount) AS total FROM data GROUP BY customer ORDER BY 1"

    desk.save(source, sql, target)

    assert target.read_text("utf-8") == "customer\ttotal\nAnn\t150\nBo\t80.5\n"


def test_several_columns_need_a_table(desk: _Desk) -> None:
    source = desk.put("sales.csv", _SALES)
    target = desk.folder / "sales.txt"

    answer = desk.save(source, "SELECT customer, amount FROM data", target)

    assert ".csv" in answer
    assert "||" in answer
    assert not target.exists()

    desk.save(source, "SELECT customer || ': ' || amount FROM data", target)
    assert target.read_text("utf-8").startswith("Ann: 120\n")


def test_nothing_found_leaves_the_file_alone(desk: _Desk) -> None:
    source = desk.put("sales.csv", _SALES)

    answer = desk.save(source, "SELECT * FROM data WHERE customer = 'Zoe'", source)

    assert answer.startswith("Error: ")
    assert "Nothing was saved" in answer
    assert source.read_text("utf-8") == _SALES


def test_a_mistake_in_the_question_names_the_columns(desk: _Desk) -> None:
    source = desk.put("sales.csv", _SALES)

    answer = desk.save(source, "SELECT price FROM data", desk.folder / "x.csv")

    assert "no such column: price" in answer
    assert "customer" in answer
    assert "UNTRUSTED" in answer
    assert not (desk.folder / "x.csv").exists()


def test_an_excel_file_is_not_written(desk: _Desk) -> None:
    source = desk.put("sales.csv", _SALES)
    target = desk.folder / "sales.xlsx"

    assert ".csv" in desk.save(source, "SELECT * FROM data", target)
    assert not target.exists()


@pytest.mark.parametrize("closed", ["source", "target"])
def test_both_files_need_permission(desk: _Desk, closed: str) -> None:
    private = desk.closed / "keys.csv"
    private.write_text("a,b\nsecret,1\n", encoding="utf-8")
    mine = desk.put("mine.csv", _SALES)
    source, target = (private, mine) if closed == "source" else (mine, private)

    answer = desk.save(source, "SELECT * FROM data", target)

    assert answer.startswith("Permission Denied")
    assert "secret" not in answer
    assert mine.read_text("utf-8") == _SALES
    assert private.read_text("utf-8") == "a,b\nsecret,1\n"


def test_a_read_only_tier_can_ask_but_not_save(tmp_path: Path) -> None:
    desk = _Desk(tmp_path, "sandbox")
    source = desk.put("sales.csv", _SALES)
    sql = "SELECT * FROM data"

    assert "Permission Denied" in desk.save(source, sql, desk.folder / "x.csv")
    assert not (desk.folder / "x.csv").exists()


@pytest.mark.skipif(os.name == "nt", reason="a link needs a right on Windows")
def test_a_link_to_a_closed_folder_is_not_followed(desk: _Desk) -> None:
    source = desk.put("sales.csv", _SALES)
    (desk.folder / "link").symlink_to(desk.closed)

    answer = desk.save(source, "SELECT * FROM data", desk.folder / "link" / "x.csv")

    assert answer.startswith("Permission Denied")
    assert list(desk.closed.iterdir()) == []


def test_a_result_that_is_too_large_is_not_saved(desk: _Desk) -> None:
    source = desk.put("n.csv", "n\n" + "1\n" * 3_000)
    target = desk.folder / "x.csv"
    sql = "SELECT a.n, printf('%1000d', 1) AS wide FROM data a, data b"

    answer = desk.save(source, sql, target)

    assert "too large" in answer
    assert not target.exists()
