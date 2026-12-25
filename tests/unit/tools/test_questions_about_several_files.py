"""BB-816: one question reads several files, so no row is written or compared by hand."""

from __future__ import annotations

from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.core.storage import CheckpointManager
from hachi.tools.file_query import register_file_query

_JAN = "date,customer,amount\n2026-01-01,Ann,120.00\n2026-01-02,Bo,1.50\n"
_FEB = "date,customer,amount\n2026-02-01,Ann,80.50\n2026-02-02,Cy,1.5\n"
_BOTH = 'SELECT * FROM "jan.csv" UNION ALL SELECT * FROM "feb.csv"'


class _Desk:
    """A folder that Hachi may use, one that it may not, and the tool for questions."""

    def __init__(self, root: Path, tier: str = "guided") -> None:
        self.folder = root / "open"
        self.closed = root / "closed"
        self.folder.mkdir()
        self.closed.mkdir()
        rules = root / "permissions.og"
        rules.write_text(generate_permissions_og(tier, custom_paths=[str(self.folder)]), "utf-8")
        self._registry = ToolRegistry()
        checkpoints = CheckpointManager(root / "checkpoints")
        register_file_query(self._registry, PermissionGate(rules), checkpoints)

    def put(self, name: str, content: str | bytes) -> Path:
        file = self.folder / name
        file.write_bytes(content.encode() if isinstance(content, str) else content)
        return file

    def ask(self, name: str, sql: str, save_as: str = "") -> str:
        arguments = {"path": str(self.folder / name), "sql": sql}
        if save_as:
            arguments["save_as"] = str(self.folder / save_as)
        return str(self._registry.execute(ToolCall(id="1", name="query_file", input=arguments)))

    def read(self, name: str) -> str:
        return (self.folder / name).read_bytes().decode()


@pytest.fixture
def desk(tmp_path: Path) -> _Desk:
    desk = _Desk(tmp_path)
    desk.put("jan.csv", _JAN)
    desk.put("feb.csv", _FEB)
    return desk


def _rows(answer: str) -> list[str]:
    """Return the rows below the names of the columns."""
    table = answer.split("\n\n", 1)[1].splitlines()
    return table[1 : next(n for n, line in enumerate(table) if line.startswith("("))]


def test_two_tables_are_put_together_as_they_are_written(desk: _Desk) -> None:
    answer = desk.ask("jan.csv", _BOTH, "all.csv")

    assert "Saved 4 rows below their column names" in answer
    assert "The sources have 2 rows and 2 rows." in answer
    assert desk.read("all.csv") == _JAN + _FEB.split("\n", 1)[1]


def test_equal_rows_of_two_files_keep_their_own_spelling(desk: _Desk) -> None:
    desk.put("a.csv", "name,n\nAnn,1.50\nBo,2\n")
    desk.put("b.csv", "name,n\nAnn,1.5\nBo,2\n")
    both = 'SELECT * FROM "a.csv" UNION ALL SELECT * FROM "b.csv"'

    answer = desk.ask("a.csv", both, "all.csv")

    assert desk.read("all.csv") == "name,n\nAnn,1.50\nBo,2\nAnn,1.5\nBo,2\n"
    assert "more than one way" not in answer
    assert "more than one way" in desk.ask("a.csv", both.replace(" ALL", ""), "once.csv")


def test_the_read_only_tier_reads_several_files_and_saves_nothing(tmp_path: Path) -> None:
    desk = _Desk(tmp_path, tier="sandbox")
    desk.put("jan.csv", _JAN)
    desk.put("feb.csv", _FEB)

    assert len(_rows(desk.ask("jan.csv", _BOTH))) == 4
    assert desk.ask("jan.csv", _BOTH, "all.csv").startswith("Permission Denied: ")
    assert not (desk.folder / "all.csv").exists()


@pytest.mark.parametrize("name", ["data", "jan.csv", "jan", '"jan.csv"'])
def test_the_first_file_has_its_usual_names(desk: _Desk, name: str) -> None:
    sql = f"SELECT SUM(amount) FROM (SELECT * FROM {name} UNION ALL SELECT * FROM feb.csv)"

    assert _rows(desk.ask("jan.csv", sql)) == ["203.5"]


@pytest.mark.parametrize("name", ["feb.csv", "feb", '"FEB.csv"', '"{folder}/feb.csv"'])
def test_another_file_is_found_by_its_name(desk: _Desk, name: str) -> None:
    table = name.replace("{folder}", str(desk.folder))
    answer = desk.ask("jan.csv", f"SELECT customer FROM {table} ORDER BY customer")

    assert _rows(answer) == ["Ann", "Cy"]
    assert "has 2 rows: date, customer, amount (number)" in answer


def test_a_name_in_a_text_stays_as_it_is(desk: _Desk) -> None:
    sql = "SELECT 'feb.csv' AS source, COUNT(*) AS n FROM feb.csv"

    assert _rows(desk.ask("jan.csv", sql)) == ["feb.csv | 2"]


def test_two_lists_are_compared_line_by_line(desk: _Desk) -> None:
    desk.put("old.txt", "Ann\nBo\nCy\n")
    desk.put("new.txt", "Cy\nAnn\nDi\n")
    sql = 'SELECT text FROM "old.txt" WHERE text NOT IN (SELECT text FROM "new.txt")'

    answer = desk.ask("old.txt", sql)

    assert _rows(answer) == ["Bo"]
    assert '"new.txt" (number, text)' in answer


def test_lines_of_two_files_are_saved_as_one(desk: _Desk) -> None:
    desk.put("a.log", "10:01 one\n10:03 three\n")
    desk.put("b.log", "10:02 two\n")
    sql = 'SELECT text FROM "a.log" UNION ALL SELECT text FROM "b.log" ORDER BY text'

    answer = desk.ask("a.log", sql, "all.log")

    assert desk.read("all.log") == "10:01 one\n10:02 two\n10:03 three\n"
    assert "The sources have 2 lines and 1 line." in answer


def test_columns_of_two_files_keep_how_they_are_written(desk: _Desk) -> None:
    desk.put("cities.csv", "customer,city,rate\nAnn, Bonn,007\nBo,Ulm,2.50\n")
    sql = (
        "SELECT jan.date, jan.amount, c.city, c.rate FROM jan "
        'JOIN "cities.csv" c ON c.customer = jan.customer'
    )

    desk.ask("jan.csv", sql, "joined.csv")

    assert desk.read("joined.csv") == (
        "date,amount,city,rate\n2026-01-01,120.00, Bonn,007\n2026-01-02,1.50,Ulm,2.50\n"
    )


def test_the_new_file_looks_like_the_first_one(desk: _Desk) -> None:
    desk.put("a.csv", b"\xef\xbb\xbfname;n\r\nAnn;1.50\r\n")
    desk.put("b.csv", 'name,n\n"Cy; Di",2.50\n')

    desk.ask("a.csv", 'SELECT * FROM "a.csv" UNION ALL SELECT * FROM "b.csv"', "all.csv")

    assert desk.read("all.csv") == '\ufeffname;n\r\nAnn;1.50\r\n"Cy; Di";2.50\r\n'


def test_columns_in_another_order_are_not_mixed(desk: _Desk) -> None:
    desk.put("mar.csv", "date,amount,customer\n2026-03-01,5,Ann\n")
    sql = _BOTH.replace("feb", "mar")

    refusal = desk.ask("jan.csv", sql, "all.csv")

    assert "Nothing was saved" in refusal
    assert "in the same order" in refusal
    assert not (desk.folder / "all.csv").exists()
    assert "in the same order" in desk.ask("jan.csv", sql)
    named = (
        "SELECT date, customer, amount FROM jan UNION ALL SELECT date, customer, amount FROM mar"
    )
    assert "Saved 3 rows" in desk.ask("jan.csv", named, "all.csv")


def test_a_file_in_a_closed_folder_stays_closed(desk: _Desk) -> None:
    secret = desk.closed / "secret.csv"
    secret.write_text("name,pin\nAnn,1234\n", "utf-8")
    (desk.folder / "link.csv").symlink_to(secret)

    for name in (str(secret), "../closed/secret.csv", "link.csv"):
        for save_as in ("", "copy.csv"):
            answer = desk.ask("jan.csv", f'SELECT * FROM "{name}"', save_as)
            assert answer.startswith("Permission Denied: ")
            assert "1234" not in answer
            assert "pin" not in answer
    assert not (desk.folder / "copy.csv").exists()


def test_a_closed_folder_does_not_tell_what_is_in_it(desk: _Desk) -> None:
    (desk.closed / "secret.csv").write_text("name\nAnn\n", "utf-8")

    there = desk.ask("jan.csv", f'SELECT * FROM "{desk.closed}/secret.csv"')
    missing = desk.ask("jan.csv", f'SELECT * FROM "{desk.closed}/other.csv"')

    assert there.replace("secret", "other") == missing


def test_a_folder_as_the_path_is_explained(desk: _Desk) -> None:
    answer = desk.ask("", _BOTH)

    assert answer.startswith(f"Error: '{desk.folder}' is a folder. Give one of its files")


def test_a_name_that_is_no_file_is_explained(desk: _Desk) -> None:
    answer = desk.ask("jan.csv", "SELECT * FROM march")

    assert "no such table: march" in answer
    assert "data has 2 rows" in answer
    assert "same folder" in answer


def test_all_files_together_stay_below_the_limit(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(PermissionGate, "max_file_size_bytes", property(lambda _gate: 100))

    assert _rows(desk.ask("jan.csv", "SELECT COUNT(*) FROM data")) == ["2"]
    assert "too large together" in desk.ask("jan.csv", _BOTH)


def test_a_file_that_cannot_be_read_is_named(desk: _Desk) -> None:
    desk.put("photo.png", b"\x89PNG\r\n\x1a\n\x00\x00")

    assert "photo.png" in desk.ask("jan.csv", 'SELECT * FROM "photo.png"')


_OLD = "id,name\n101,Ann\n102,Bo\n103,Cy\n"
_NEW = "id,name\n101,Ann\n102,Bo\nK-17,Di\n"


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT id FROM "old.csv" EXCEPT SELECT id FROM "new.csv"',
        'SELECT * FROM "old.csv" UNION SELECT * FROM "new.csv"',
        'SELECT DISTINCT id FROM (SELECT * FROM "old.csv" UNION ALL SELECT * FROM "new.csv")',
        'WITH b AS (SELECT id FROM "new.csv") SELECT id FROM "old.csv" INTERSECT SELECT id FROM b',
    ],
)
def test_numbers_and_texts_are_not_compared_with_each_other(desk: _Desk, sql: str) -> None:
    """BB-826: one id such as K-17 made every id of that file a text, and none was the same."""
    desk.put("old.csv", _OLD)
    desk.put("new.csv", _NEW)

    answer = desk.ask("old.csv", sql, "out.csv")

    assert answer.startswith("Error")
    assert "CAST" in answer
    assert not (desk.folder / "out.csv").exists()


def test_numbers_are_compared_as_texts_on_request(desk: _Desk) -> None:
    desk.put("old.csv", _OLD)
    desk.put("new.csv", _NEW)
    ids = "SELECT CAST(id AS TEXT) AS id FROM"

    assert _rows(desk.ask("old.csv", f'{ids} "old.csv" EXCEPT {ids} "new.csv"')) == ["103"]
    both = 'SELECT * FROM "old.csv" UNION ALL SELECT * FROM "new.csv"'
    assert "Saved 6 rows" in desk.ask("old.csv", both, "all.csv")
    names = 'SELECT name FROM "old.csv" EXCEPT SELECT name FROM "new.csv"'
    assert _rows(desk.ask("old.csv", names)) == ["Cy"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 AS month, * FROM 'jan.csv' UNION ALL SELECT 3 AS month, * FROM 'mar.csv'",
        'SELECT date, customer FROM "jan.csv" UNION ALL SELECT customer, date FROM "mar.csv"',
    ],
)
def test_columns_are_not_mixed_behind_a_label(desk: _Desk, sql: str) -> None:
    """BB-826: a label before the star hid that the columns were in another order."""
    desk.put("mar.csv", "date,amount,customer\n2026-03-01,5.00,Bo\n")

    answer = desk.ask("jan.csv", sql, "all.csv")

    assert answer.startswith("Error")
    assert "same order" in answer


def test_a_table_in_a_condition_can_have_other_columns(desk: _Desk) -> None:
    desk.put("known.csv", "who\nAnn\n")
    known = 'WHERE customer IN (SELECT who FROM "known.csv")'

    answer = desk.ask("jan.csv", f"{_BOTH} {known}", "all.csv")

    assert "Saved 3 rows" in answer
    assert desk.read("all.csv") == f"{_JAN}2026-02-01,Ann,80.50\n"


def test_joined_tables_keep_how_they_are_written(desk: _Desk) -> None:
    """BB-830: a row out of two tables lost its n/a, and 80.50 became 80.5."""
    desk.put("a.csv", "id,name,price\n1,Ann,80.50\n2,Bo,n/a\n3,Cy,7.00\n4,Di,7\n")
    desk.put("b.csv", "id,city\n1,Bonn\n2,Ulm\n3,-\n4,Bern\n")
    sql = 'SELECT a.*, b.city FROM "a.csv" a LEFT JOIN "b.csv" b ON a.id = b.id'

    desk.ask("a.csv", sql, "out.csv")

    rows = ["1,Ann,80.50,Bonn", "2,Bo,n/a,Ulm", "3,Cy,7.00,-", "4,Di,7,Bern"]
    assert desk.read("out.csv") == "\n".join(["id,name,price,city", *rows, ""])


@pytest.mark.parametrize("alias", ["", " AS amount"])
def test_a_column_can_have_another_name_in_each_file(desk: _Desk, alias: str) -> None:
    desk.put("jan.csv", "date,customer,amount\n2026-01-01,Ann,120.00\n2026-01-02,Ed,n/a\n")
    desk.put("feb.csv", "date,customer,total\n2026-02-01,Bo,80.50\n2026-02-02,Cy,n/a\n")
    first = 'SELECT date, customer, amount FROM "jan.csv"'
    second = f'SELECT date, customer, total{alias} FROM "feb.csv"'

    desk.ask("jan.csv", f"{first} UNION ALL {second}", "all.csv")

    feb = "2026-02-01,Bo,80.50\n2026-02-02,Cy,n/a\n"
    assert desk.read("all.csv") == f"{desk.read('jan.csv')}{feb}"


def test_a_row_without_a_partner_has_no_mark(desk: _Desk) -> None:
    desk.put("a.csv", "id,name\n1,Ann\n2,Bo\n3,Cy\n")
    desk.put("b.csv", "id,price\n1,n/a\n2,7.50\n")
    join = 'FROM "a.csv" a LEFT JOIN "b.csv" b ON a.id = b.id'

    answer = desk.ask("a.csv", f"SELECT b.price {join}", "prices.csv")

    assert desk.read("prices.csv") == 'price\n""\n7.50\n""\n'
    assert "such as n/a, can be an empty cell now" in answer

    desk.ask("a.csv", f"SELECT a.name, b.id, b.price {join}", "out.csv")
    assert desk.read("out.csv") == "name,id,price\nAnn,1,n/a\nBo,2,7.50\nCy,,\n"


def test_a_mark_alone_in_its_row_stays(desk: _Desk) -> None:
    desk.put("a.csv", "price\n5.00\nn/a\n7.50\n")
    desk.put("b.csv", "price\nn/a\n1.10\n")

    desk.ask("a.csv", 'SELECT * FROM "a.csv" UNION ALL SELECT * FROM "b.csv"', "all.csv")

    assert desk.read("all.csv") == "price\n5.00\nn/a\n7.50\nn/a\n1.10\n"


def test_a_choice_around_several_files_keeps_the_other_cells(desk: _Desk) -> None:
    desk.put("feb.csv", "date,customer,total\n2026-02-01,Bo,80.50\n2026-02-02,Cy,n/a\n")
    both = 'SELECT * FROM "jan.csv" UNION ALL SELECT date, customer, total AS amount FROM "feb.csv"'
    choice = "CASE WHEN customer = 'Cy' THEN 1 ELSE amount END AS amount"

    desk.ask("jan.csv", f"SELECT date, customer, {choice} FROM ({both})", "all.csv")

    feb = "2026-02-01,Bo,80.50\n2026-02-02,Cy,1\n"
    assert desk.read("all.csv") == f"{desk.read('jan.csv')}{feb}"


@pytest.mark.parametrize(
    ("sql", "refused"),
    [
        ("SELECT id, COUNT(*) FROM ({}) GROUP BY id", True),
        ("SELECT * FROM ({}) WHERE id = 101", True),
        ("SELECT name, COUNT(*) FROM ({}) GROUP BY name", False),
        ("SELECT * FROM ({}) LIMIT 3", False),
    ],
)
def test_only_a_column_that_matters_is_refused(desk: _Desk, sql: str, refused: bool) -> None:
    desk.put("old.csv", _OLD)
    desk.put("new.csv", _NEW)
    both = 'SELECT * FROM "old.csv" UNION ALL SELECT * FROM "new.csv"'

    answer = desk.ask("old.csv", sql.format(both))

    assert answer.startswith("Error") is refused


def test_a_question_that_calls_itself_comes_to_an_end(desk: _Desk) -> None:
    sql = "WITH n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT x FROM n LIMIT 3"

    assert _rows(desk.ask("jan.csv", sql)) == ["1", "2", "3"]


@pytest.mark.parametrize(
    ("sql", "last"),
    [
        (
            "SELECT 'Jan' AS month, * FROM \"jan.csv\" UNION ALL SELECT 'Feb', * FROM \"feb.csv\"",
            "Feb,2026-02-01,Ann,80.50",
        ),
        (
            "SELECT *, 'jan' AS source FROM \"jan.csv\" UNION ALL SELECT *, 'feb' FROM \"feb.csv\"",
            "2026-02-01,Ann,80.50,feb",
        ),
        ("SELECT * FROM data UNION ALL SELECT 'Total', '', COUNT(*) FROM data", "Total,,2"),
    ],
)
def test_only_the_first_select_has_to_name_a_label(desk: _Desk, sql: str, last: str) -> None:
    """BB-838: a label or a total row was called a column in another order."""
    answer = desk.ask("jan.csv", sql, "all.csv")

    assert answer.startswith("Saved"), answer
    assert last in desk.read("all.csv").splitlines()


def test_columns_are_not_mixed_by_a_with_inside_of_brackets(desk: _Desk) -> None:
    desk.put("mar.csv", "date,amount,customer\n2026-03-01,5.00,Bo\n")
    both = 'WITH a AS (SELECT * FROM "jan.csv"), b AS (SELECT * FROM "mar.csv")'
    sql = f"SELECT * FROM ({both} SELECT * FROM a UNION ALL SELECT * FROM b)"

    assert "same order" in desk.ask("jan.csv", sql, "all.csv")


@pytest.mark.parametrize(
    ("cells", "sql", "expected"),
    [
        (["+49 170 1234567", "+49 30 5550142"], "MAX(x)", "+49 30 5550142"),
        (["0041", "0042"], "MAX(x)", "0042"),
        (["01067", "01069"], "MIN(x)", "01067"),
        (["+1200.00", "20.50"], "SUM(x)", "1220.5"),
        (["12.50 €", "2.00 €"], "SUM(x)", "14.5"),
        (["5%", "7%"], "AVG(x)", "6"),
    ],
)
def test_what_sqlite_reads_right_is_answered(
    desk: _Desk, cells: list[str], sql: str, expected: str
) -> None:
    """BB-839: the latest phone number and invoice number were refused as amounts."""
    desk.put("a.csv", "x\n" + "\n".join(cells) + "\n")

    assert _rows(desk.ask("a.csv", f"SELECT {sql} AS found FROM data"))[-1] == expected


def test_amounts_that_were_made_numbers_keep_their_name(desk: _Desk) -> None:
    """BB-839: the refusal told the model to do what it had just done."""
    desk.put("bank.csv", 'text,amount\nRent,"1,200.00"\nTea,20.00\n')
    clean = "SELECT text, CAST(REPLACE(amount, ',', '') AS REAL) AS amount FROM data"

    answer = desk.ask("bank.csv", f"WITH c AS ({clean}) SELECT SUM(amount) AS total FROM c")

    assert _rows(answer) == ["1220"]
    assert "to_number" in desk.ask("bank.csv", "SELECT SUM(amount) AS amount FROM data")


def test_a_sign_in_front_of_an_amount_is_no_obstacle(desk: _Desk) -> None:
    """CAST makes 0 of $1,200.00."""
    desk.put("bank.csv", 'text,amount\nRent,"$1,200.00"\nTea,"$20.00"\n')

    assert "which is 1200 for '$1,200.00'" in desk.ask("bank.csv", "SELECT SUM(amount) FROM data")
    assert _rows(desk.ask("bank.csv", "SELECT SUM(to_number(amount)) FROM data")) == ["1220"]


def test_a_check_for_a_missing_value_compares_nothing(desk: _Desk) -> None:
    desk.put("old.csv", _OLD)
    desk.put("new.csv", _NEW)
    both = 'SELECT * FROM "old.csv" UNION ALL SELECT * FROM "new.csv"'

    answer = desk.ask("old.csv", f"SELECT * FROM ({both}) WHERE id IS NOT NULL", "all.csv")

    assert answer.startswith("Saved 6 rows")
    assert "CAST" in desk.ask("old.csv", f"SELECT * FROM ({both}) WHERE id = 101")


@pytest.mark.parametrize(
    "sql",
    [
        "WITH p AS ({both}) SELECT a.id FROM p a LEFT JOIN p b ON a.id = b.id WHERE b.id IS NULL",
        "SELECT x.id FROM ({both}) x JOIN ({both}) y USING (id)",
        "SELECT x.id FROM ({both}) x NATURAL JOIN ({both}) y",
        "SELECT SUM(CASE WHEN id = 101 THEN 1 END) AS found FROM ({both})",
        "SELECT SUM(101 = p.id) AS found FROM ({both}) p",
        "SELECT '101' IN ({ids}) AS found FROM lines",
        "SELECT number FROM lines WHERE text NOT IN ({ids})",
        "SELECT COUNT(*) OVER (PARTITION BY id) AS found FROM ({both})",
        "SELECT MAX(p.id) AS found FROM ({both}) p",
    ],
)
def test_each_way_to_compare_is_refused_for_mixed_kinds(desk: _Desk, sql: str) -> None:
    """BB-849: a join found nothing for 101 in one file and '101' in the other one."""
    desk.put("old.csv", _OLD)
    desk.put("new.csv", _NEW)
    both = 'SELECT * FROM "old.csv" UNION ALL SELECT * FROM "new.csv"'

    answer = desk.ask("old.csv", sql.format(both=both, ids=both.replace("*", "id")))

    assert '"id" has numbers in one SELECT and texts in another' in answer


def test_prices_are_compared_as_numbers(desk: _Desk) -> None:
    """BB-838: as texts, 80.50 and 80.5 were different prices."""
    desk.put("old.csv", "sku,price\nA1,80.50\nA2,7.00\n")
    desk.put("new.csv", "sku,price\nA1,80.50\nA2,on request\n")

    answer = desk.ask("old.csv", 'SELECT * FROM "new.csv" EXCEPT SELECT * FROM "old.csv"')

    assert "Use to_number(...) for this column" in answer
    assert "AS TEXT" not in answer
    price = "sku, to_number(price) AS price"
    changed = f'SELECT {price} FROM "new.csv" EXCEPT SELECT {price} FROM "old.csv"'
    assert _rows(desk.ask("old.csv", f"SELECT sku FROM ({changed})")) == ["A2"]
