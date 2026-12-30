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
        return self.call("query_file", path=str(source), sql=sql, save_as=str(target))


@pytest.fixture
def desk(tmp_path: Path) -> _Desk:
    return _Desk(tmp_path)


def test_the_rows_of_one_customer_become_a_file_with_the_same_figures(desk: _Desk) -> None:
    source = desk.put("sales.csv", _SALES)
    target = desk.folder / "new" / "ann.csv"

    answer = desk.save(source, "SELECT * FROM data WHERE customer = 'Ann'", target)

    assert answer == (
        f"Saved 2 rows below their column names in '{target}'. The source has 3 rows."
    )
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

    assert answer == f"Saved 3 lines in '{names}'. The source has 3 lines."
    assert names.read_text("utf-8") == "Ann, Dr.\nKim\nKim\n"
    assert "Restored" in desk.call("rollback_changes")
    assert names.read_text("utf-8") == "Kim\nAnn, Dr.\nKim\n"


def test_whole_lines_of_a_table_stay_as_they_are(desk: _Desk) -> None:
    source = desk.put("sales.csv", 'item,n\n"a, b",1\nc,2\n"a, b",1\n')
    sql = "SELECT text FROM lines GROUP BY text ORDER BY MIN(number)"

    answer = desk.save(source, sql, source)

    assert answer == f"Saved 3 lines in '{source}'. The source has 4 lines."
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


def test_columns_are_not_glued_together_for_a_table(desk: _Desk) -> None:
    """BB-799: the whole row became one quoted cell."""
    source = desk.put("sales.csv", _SALES)
    target = desk.folder / "x.csv"

    answer = desk.save(source, "SELECT customer || ',' || amount AS line FROM data", target)

    assert "SELECT a, b" in answer
    assert not target.exists()

    desk.save(source, "SELECT customer || ', ' || amount AS label FROM data", target)
    assert target.read_text("utf-8").startswith('label\n"Ann, 120"\n')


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


_NO_DOUBLES = "SELECT text FROM lines GROUP BY text ORDER BY MIN(number)"
_ALL = "SELECT * FROM data"


@pytest.mark.parametrize(
    ("content", "sql", "expected"),
    [
        ("pkg,v\nb,3.10\na,3.1\n", f"{_ALL} ORDER BY pkg", "pkg,v\na,3.1\nb,3.10\n"),
        ("version\n3.10\n3.1\n3.10\n", "SELECT DISTINCT * FROM data", "version\n3.10\n3.1\n"),
        ("w,n\na,1.000000000000000001\nb,1.000000000000000002\n", _ALL, None),
        ('code,n\n" A1 ",1\nB2  ,-0\n', _ALL, None),
        ("a,b\nx,n/a\ny,-\nz,3\n", _ALL, None),
        ("id,name,name,\n1,a,b,c\n", _ALL, None),
        ('id,note\r\n1,"a\nb"\r\n2,x\r\n', _ALL, None),
        ("id,name\n1,Ann\n", "SELECT name, id FROM data", "name,id\nAnn,1\n"),
        ("id,cost\n1,80.50\n", "SELECT cost, id, id + 1 AS next FROM data", None),
        ('team\tn\n"A" team\t1\n', _ALL, None),
    ],
    ids=[
        "equal numbers",
        "versions",
        "long numbers",
        "spaces",
        "marks for a missing value",
        "names given twice",
        "line breaks in cells",
        "columns in another order",
        "a calculated column",
        "quotes between tabs",
    ],
)
def test_what_is_not_calculated_stays_as_it_was(
    desk: _Desk, content: str, sql: str, expected: str | None
) -> None:
    """BB-796: a value was looked up by its number, and 3.1 is the same number as 3.10."""
    if "next" in sql:
        expected = "cost,id,next\n80.50,1,2\n"
    source = desk.put("a.tsv" if "\t" in content else "a.csv", content)

    answer = desk.save(source, sql, source)

    assert source.read_bytes().decode() == (expected or content), answer


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        ("CAST(cost AS INTEGER) AS cost", "id,cost\n1,120\n2,80\n"),
        ("ROUND(cost) AS cost", "id,cost\n1,120\n2,81\n"),
        ("ROUND(cost) cost", "id,cost\n1,120\n2,81\n"),
        ("cost AS amount", "id,amount\n1,120.00\n2,80.60\n"),
        ("cost / 1e12 AS cost", "id,cost\n1,1.2e-10\n2,8.06e-11\n"),
    ],
)
def test_a_changed_column_is_saved_the_way_it_was_asked(
    desk: _Desk, column: str, expected: str
) -> None:
    source = desk.put("a.csv", "id,cost\n1,120.00\n2,80.60\n")

    desk.save(source, f"SELECT id, {column} FROM data", source)

    assert source.read_text("utf-8") == expected


@pytest.mark.parametrize(
    ("content", "sql", "expected"),
    [
        ('id,text\n1,"a, b"\n1,"a, b"\n2,c\n', _NO_DOUBLES, 'id,text\n1,"a, b"\n2,c\n'),
        (
            'id,note\n1,"Hi\nBye"\n2,"Yo\nBye"\n3,x\n3,x\n',
            _NO_DOUBLES,
            'id,note\n1,"Hi\nBye"\n2,"Yo\nBye"\n3,x\n',
        ),
        ('a,b\n"1,2",x  \n', "SELECT RTRIM(text) FROM lines", 'a,b\n"1,2",x\n'),
    ],
    ids=["a column called text", "cells with line breaks", "a changed line"],
)
def test_the_lines_of_a_table_are_whole_rows(
    desk: _Desk, content: str, sql: str, expected: str
) -> None:
    """BB-796: they were quoted again as one column, or a cell was cut in two."""
    source = desk.put("a.csv", content)

    desk.save(source, sql, source)

    assert source.read_text("utf-8") == expected


def test_rows_that_differ_only_in_their_spelling_are_mentioned(desk: _Desk) -> None:
    source = desk.put("a.csv", "cost\n5\n5.0\n7\n")

    answer = desk.save(source, "SELECT DISTINCT * FROM data", source)

    assert source.read_text("utf-8") == "cost\n5\n7\n"
    assert "written in more than one way" in answer


@pytest.mark.parametrize(
    ("name", "target", "separator"),
    [("a.tsv", "b.csv", ","), ("a.csv", "b.tsv", "\t"), ("a.csv", "b.csv", ";")],
)
def test_a_new_file_has_the_separator_of_its_kind(
    desk: _Desk, name: str, target: str, separator: str
) -> None:
    source = desk.put(name, "x;y\n1;2\n".replace(";", "\t" if name == "a.tsv" else ";"))

    desk.save(source, _ALL, desk.folder / target)

    assert (desk.folder / target).read_text("utf-8") == f"x{separator}y\n1{separator}2\n"


def test_another_encoding_is_mentioned(desk: _Desk) -> None:
    source = desk.put("a.csv", "Stadt;n\nKöln;1\n".encode("cp1252"))

    assert "UTF-8" in desk.save(source, _ALL, source)
    assert source.read_text("utf-8") == "Stadt;n\nKöln;1\n"


def test_a_mistake_in_the_question_comes_before_the_permission(desk: _Desk) -> None:
    source = desk.put("a.csv", _SALES)

    answer = desk.save(source, "SELECT price FROM data", desk.closed / "x.csv")

    assert "no such column: price" in answer


def test_the_size_limit_counts_bytes(desk: _Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PermissionGate, "max_file_size_bytes", property(lambda _gate: 2_000))
    source = desk.put("a.csv", "n\n1\n")
    target = desk.folder / "b.csv"

    sql = "SELECT replace(printf('%0900d', n), '0', '漢') AS x FROM data"

    assert "too large" in desk.save(source, sql, target)
    assert not target.exists()


def test_a_full_disk_says_how_to_get_the_file_back(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = desk.put("a.csv", _SALES)

    write = Path.write_bytes

    def _write_a_part(path: Path, data: bytes) -> int:
        if path.name != source.name:  # The copy for rollback_changes.
            return write(path, data)
        write(path, data[:10])
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as full_disk:
        full_disk.setattr(Path, "write_bytes", _write_a_part)
        answer = desk.save(source, _ALL, source)

    assert "No space left" in answer
    assert "rollback_changes" in answer
    desk.call("rollback_changes")
    assert source.read_text("utf-8") == _SALES


_PRICES = "id,name,price\n1,Pen,1.50\n2,Ink,n/a\n3,Pad,2.00\n4,Fee,0.12345678901234567\n"


@pytest.mark.parametrize(
    ("price", "changes"),
    [
        ("CASE WHEN id = 1 THEN 1.75 ELSE price END AS price", ("1.50", "1.75")),
        ("COALESCE(price, 0) AS price", ("n/a", "0")),
        ("COALESCE(price, 0) price", ("n/a", "0")),
    ],
)
def test_a_changed_value_leaves_the_others_as_they_are(
    desk: _Desk, price: str, changes: tuple[str, str]
) -> None:
    source = desk.put("prices.csv", _PRICES)

    desk.save(source, f"SELECT id, name, {price} FROM data", source)

    assert source.read_text("utf-8") == _PRICES.replace(*changes)


@pytest.mark.parametrize(
    ("name", "sql"),
    [
        ("t", "SELECT * FROM data AS t ORDER BY t.id"),
        ("order", "SELECT * FROM data WHERE id < (SELECT MAX(id) + 1 FROM data) ORDER BY id"),
        ("integer", "SELECT * FROM data ORDER BY CAST(id AS INTEGER)"),
        ("b", "SELECT * FROM data -- as b"),
    ],
)
def test_a_column_can_be_called_like_a_word_of_the_question(
    desk: _Desk, name: str, sql: str
) -> None:
    text = f"id,{name}\n1,20.50\n2,n/a\n3,0.12345678901234567\n"
    source = desk.put("a.csv", text)

    desk.save(source, sql, source)

    assert source.read_text("utf-8") == text


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT text FROM lines WHERE number = 1 OR number IN "
        "(SELECT rowid + 1 FROM data WHERE cost > 4)",
        "SELECT l.text FROM lines l LEFT JOIN data d ON d.rowid + 1 = l.number "
        "WHERE d.cost > 4 OR l.number = 1",
    ],
)
def test_whole_lines_can_be_chosen_by_a_column(desk: _Desk, sql: str) -> None:
    source = desk.put("s.csv", 'id,name,cost\n1,"a, b",5\n2,c,80.50\n3,d,1\n')

    desk.save(source, sql, source)

    assert source.read_text("utf-8") == 'id,name,cost\n1,"a, b",5\n2,c,80.50\n'


def test_a_file_that_is_no_table_is_not_saved_as_one(desk: _Desk) -> None:
    names = ",".join(f"q{number}" for number in range(501))
    text = f"{names}\n{names}\n"
    source = desk.put("wide.csv", text)

    answer = desk.save(source, "SELECT DISTINCT * FROM data", source)

    assert "can't be read as a table" in answer
    assert source.read_text("utf-8") == text
    assert "Saved 1 line " in desk.save(source, "SELECT DISTINCT text FROM lines", source)


def test_a_saved_comparison_with_a_text_is_mentioned(desk: _Desk) -> None:
    source = desk.put("a.csv", "id,amount,note\n1,on request,7\n2,900,x\n3,50,y\n")
    target = desk.folder / "big.csv"

    answer = desk.save(source, "SELECT * FROM data WHERE amount = 900", target)

    assert "amount (text, because only 2 of 3 are numbers)" in answer
    assert "note (" not in answer
    assert "text, because" not in desk.save(source, "SELECT * FROM data ORDER BY id", target)


@pytest.mark.parametrize("name", ["s.tsv", "s.csv"])
def test_lines_with_another_separator_are_not_saved_as_a_table(desk: _Desk, name: str) -> None:
    source = desk.put(name, "a\tb\n1\t2\n1\t2\n")
    target = desk.folder / ("b.csv" if name == "s.tsv" else "b.tsv")

    answer = desk.save(source, "SELECT DISTINCT text FROM lines", target)

    if name == "s.tsv":
        assert "SELECT DISTINCT * FROM data" in answer
        assert not target.exists()
    else:
        assert target.read_text("utf-8") == "a\tb\n1\t2\n"


def test_line_breaks_in_cells_do_not_decide_the_line_ends(desk: _Desk) -> None:
    text = 'id,note\r\n1,"x\ny"\r\n2,"a\nb\nc\nd"\r\n'
    source = desk.put("a.csv", text)

    desk.save(source, "SELECT * FROM data ORDER BY id", source)

    assert source.read_bytes().decode() == text


def test_removing_double_lines_gets_no_advice_to_group(desk: _Desk) -> None:
    lines = "".join(f"Street {number}\n" for number in range(30))
    source = desk.put("a.txt", f"{lines}Street 1\n")
    sql = "SELECT text FROM lines GROUP BY text ORDER BY MIN(number)"

    assert "Almost" not in desk.save(source, sql, source)
