"""BB-783: figures from a file come from a calculation, not from the model's head."""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.tools import _table_questions, file_query
from hachi.tools.file_query import register_file_query

_SALES = "date,customer,amount\n2026-10-01,Ann,120\n2026-10-02,Bo,80.5\n2026-10-03,Ann,30\n"


class _Files:
    """A folder that Hachi may read, and the tool that answers questions about it."""

    def __init__(self, root: Path) -> None:
        self.folder = root / "open"
        self.closed = root / "closed"
        self.folder.mkdir()
        self.closed.mkdir()
        rules = root / "permissions.og"
        rules.write_text(generate_permissions_og("guided", custom_paths=[str(self.folder)]))
        self._registry = ToolRegistry()
        register_file_query(self._registry, PermissionGate(rules))

    def ask(self, name: str, content: str | bytes | None, sql: str) -> str:
        path = self.folder / name
        if isinstance(content, str):
            path.write_text(content, encoding="utf-8")
        elif content is not None:
            path.write_bytes(content)
        call = ToolCall(id="1", name="query_file", input={"path": str(path), "sql": sql})
        return str(self._registry.execute(call))


@pytest.fixture
def files(tmp_path: Path) -> _Files:
    return _Files(tmp_path)


def _rows(answer: str) -> list[str]:
    """Return the lines below the description of the table, without the count and the label."""
    *rows, count, _label = answer.split("\n\n", 1)[1].splitlines()
    assert count == f"({len(rows) - 1} {'row' if len(rows) == 2 else 'rows'})"
    return rows


def test_a_table_is_summed_by_its_column_names(files: _Files) -> None:
    sql = "SELECT customer, SUM(amount) AS total FROM data GROUP BY customer ORDER BY total DESC"

    answer = files.ask("sales.csv", _SALES, sql)

    assert "data has 3 rows: date, customer, amount (number)" in answer
    assert _rows(answer) == ["customer | total", "Ann | 150", "Bo | 80.5"]
    assert "UNTRUSTED" in answer


def test_the_lines_of_any_text_can_be_counted_and_taken_apart(files: _Files) -> None:
    log = "10:01 ERROR disk full id=1\n10:02 INFO ok id=2\n10:03 ERROR disk full id=3\n"
    sql = (
        "SELECT split_part(split_part(text, 'ERROR ', 2), ' id=', 1) AS error, COUNT(*) AS n "
        "FROM lines WHERE text LIKE '%ERROR%' GROUP BY error"
    )

    assert _rows(files.ask("app.log", log, sql)) == ["error | n", "disk full | 2"]


def test_the_first_of_each_double_line_is_kept_in_order(files: _Files) -> None:
    sql = "SELECT text FROM lines GROUP BY text ORDER BY MIN(number)"

    assert _rows(files.ask("names.txt", "Cy\nAnn\nCy\nBo\nAnn\n", sql)) == [
        "text",
        "Cy",
        "Ann",
        "Bo",
    ]


@pytest.mark.parametrize(
    ("cells", "note"),
    [
        (["₹1,20,000", "₹8,450"], "cost (amounts, sorted by their value; to calculate use to_num"),
        (["1.200,50 €", "3,00 €"], "to_number(cost), which is 1200.5 for '1.200,50 €'"),
        (["12", "about 9"], "cost (text, because only 1 of 2 are numbers)"),
        (["12", "about 9", "1.300 €"], "1 of 3 are numbers; to calculate use to_number(cost), wh"),
    ],
)
def test_amounts_that_are_no_numbers_are_named(files: _Files, cells: list[str], note: str) -> None:
    table = "item;cost\n" + "".join(f"x;{cell}\n" for cell in cells)

    answer = files.ask("costs.csv", table, "SELECT SUM(cost) FROM data")

    assert note in answer


def test_codes_and_dates_stay_text(files: _Files) -> None:
    table = "zip,day,none\n01067,2026-10-01,\n10115,2026-10-02,\n"

    answer = files.ask("places.csv", table, "SELECT zip FROM data WHERE zip < '02000'")

    assert "(number)" not in answer
    assert _rows(answer) == ["zip", "01067"]


def test_a_number_can_be_compared_with_a_text(files: _Files) -> None:
    sql = "SELECT COUNT(*) AS n FROM data WHERE amount = '120'"

    assert _rows(files.ask("sales.csv", _SALES, sql)) == ["n", "1"]


def test_empty_cells_do_not_count_in_an_average(files: _Files) -> None:
    table = "a,b\nx,10\ny,\nz,n/a\nw,20\n"

    answer = files.ask("t.csv", table, "SELECT AVG(b) AS average, COUNT(b) AS n FROM data")

    assert _rows(answer) == ["average | n", "15 | 2"]


@pytest.mark.parametrize(
    ("table", "names"),
    [
        ("Total amount,total AMOUNT,\n1,2,3\n", '"Total amount" (number), "total AMOUNT_2" '),
        ("2026-10-01,Ann,120\n2026-10-02,Bo,80\n", "column_1, column_2, column_3 (number)"),
        ("region,2024,2025\nnorth,5,6\n", 'region, "2024" (number), "2025" (number)'),
        ("a,b\n1,2,3\n4\n", "a (number), b (number), column_3 (number)"),
    ],
)
def test_columns_get_names_that_a_question_can_use(files: _Files, table: str, names: str) -> None:
    assert names in files.ask("t.csv", table, "SELECT * FROM data")


@pytest.mark.parametrize(
    "content",
    [
        _SALES.replace("\n", "\r\n").encode(),
        b"\xef\xbb\xbf" + _SALES.encode(),
        _SALES.replace(",", ";").encode(),
        _SALES.replace(",", "\t").encode(),
        _SALES.encode("utf-16"),
        _SALES.replace("Ann", '"A, n\nn"').encode(),
    ],
    ids=["crlf", "bom", "semicolons", "tabs", "utf-16", "quoted"],
)
def test_tables_of_other_programs_are_read(files: _Files, content: bytes) -> None:
    answer = files.ask("sales.csv", content, "SELECT SUM(amount) AS s, MIN(date) AS d FROM data")

    assert _rows(answer) == ["s | d", "230.5 | 2026-10-01"]


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM data",
        "UPDATE data SET amount = 0",
        "CREATE TABLE x (a)",
        "PRAGMA table_info(data)",
        "SELECT * FROM pragma_database_list",
        "ATTACH DATABASE '{folder}/new.db' AS other",
        "VACUUM INTO '{folder}/new.db'",
        "SELECT load_extension('x')",
        "SELECT 1; SELECT 2",
    ],
)
def test_nothing_but_one_select_runs(files: _Files, sql: str) -> None:
    answer = files.ask("sales.csv", _SALES, sql.format(folder=files.folder))

    assert answer.startswith("Error: ")
    assert [path.name for path in files.folder.iterdir()] == ["sales.csv"]
    assert (files.folder / "sales.csv").read_text() == _SALES


def test_each_sheet_of_a_workbook_is_a_table(files: _Files) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    workbook.active.title = "Costs"
    for row in (("item", "price"), ("tea\nand\tcake", 4.5), ("bread", 3)):
        workbook.active.append(row)
    workbook.create_sheet("Staff").append(("name",))
    workbook["Staff"].append(("Ann",))
    workbook.save(files.folder / "shop.xlsx")
    sql = "SELECT SUM(price) AS s, COUNT(*) AS n, (SELECT name FROM data_2) AS who FROM data"

    answer = files.ask("shop.xlsx", None, sql)

    assert "data (sheet 'Costs') has 2 rows: item, price (number)" in answer
    assert "data_2 (sheet 'Staff') has 1 row: name" in answer
    assert _rows(answer) == ["s | n | who", "7.5 | 2 | Ann"]


def test_the_first_sheet_with_rows_is_the_data(files: _Files) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    workbook.create_sheet("Costs").append(("item", "price"))
    workbook["Costs"].append(("tea", 4.5))
    workbook.save(files.folder / "shop.xlsx")

    answer = files.ask("shop.xlsx", None, "SELECT SUM(price) AS s FROM data")

    assert _rows(answer) == ["s", "4.5"]


def test_a_day_in_a_workbook_has_no_time(files: _Files) -> None:
    """Excel keeps a day as midnight, so every date ended with 00:00:00."""
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    workbook.active.append(("day", "start"))
    workbook.active.append((datetime(2026, 1, 2), datetime(2026, 1, 2, 9, 30)))
    workbook.save(files.folder / "days.xlsx")

    answer = files.ask("days.xlsx", None, "SELECT * FROM data")

    assert _rows(answer) == ["day | start", "2026-01-02 | 2026-01-02 09:30:00"]


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        ("region,2026-01\nWest,5\nEast,7\n", 'SELECT SUM("2026-01") AS s FROM data', "12"),
        ("n,18-24\nWest,5\n", 'SELECT SUM("18-24") AS s FROM data', "5"),
        ("version\n3.1\n3.10\n", "SELECT COUNT(DISTINCT version) AS s FROM data", "2"),
        ("x,n\na,2.5e-11\n", "SELECT n AS s FROM data", "2.5e-11"),
        ("x,n\na,0.1\nb,0.2\n", "SELECT SUM(n) AS s FROM data", "0.3"),
        ("n\tPrice, net, EUR\nx\t5\n", 'SELECT MAX("Price, net, EUR") AS s FROM data', "5"),
        ('"Last, First, Title";n\n"Bo, Ann, Dr.";5\n', "SELECT SUM(n) AS s FROM data", "5"),
        ("a;b\n1,5;2\n3,5;4\n", "SELECT SUM(b) AS s FROM data", "6"),
    ],
)
def test_tables_that_are_easy_to_misread(files: _Files, table: str, sql: str, rows: str) -> None:
    """BB-797: a wrong figure without an error is worse than none."""
    assert _rows(files.ask("t.csv", table, sql)) == ["s", rows]


def test_a_point_between_thousands_is_no_decimal_point(files: _Files) -> None:
    table = "name;cost\na;1.200\nb;3.450\nc;950\n"

    answer = files.ask("t.csv", table, "SELECT SUM(cost) AS s FROM data")

    assert "to_number(cost), which is 1200 for '1.200'" in answer
    total = files.ask("t.csv", table, "SELECT SUM(to_number(cost)) AS s FROM data")
    assert _rows(total) == ["s", "5600"]


@pytest.mark.skipif(sys.version_info < (3, 12), reason="Python 3.11 can't switch it off")
def test_a_wrong_name_in_double_quotes_is_a_mistake(files: _Files) -> None:
    answer = files.ask("sales.csv", _SALES, 'SELECT SUM("Amount_") AS s FROM data')

    assert "no such column" in answer


@pytest.mark.parametrize(
    ("sql", "is_mentioned"),
    [
        ("SELECT SUM(b) / COUNT(*) AS s FROM data", True),
        ("SELECT SUM(b) * 1.0 / COUNT(*) AS s FROM data", False),
        ("SELECT AVG(b) / 2 AS s FROM data", False),
        ("SELECT '1/2' AS s FROM data", False),
    ],
)
def test_a_division_that_drops_the_rest_is_mentioned(
    files: _Files, sql: str, is_mentioned: bool
) -> None:
    answer = files.ask("t.csv", "a,b\nx,1\ny,2\n", sql)

    assert ("drops the rest" in answer) == is_mentioned


def test_a_mistake_in_the_question_shows_the_columns(files: _Files) -> None:
    answer = files.ask("sales.csv", _SALES, "SELECT price FROM data")

    assert answer.startswith("Error: no such column: price")
    assert "date, customer, amount (number)" in answer


def test_an_endless_question_ends(files: _Files, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_table_questions, "MOST_SECONDS", 0.3)
    endless = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT MAX(i) FROM n"

    assert "took longer" in files.ask("sales.csv", _SALES, endless)


def test_the_advice_for_a_slow_join_is_fast(files: _Files, monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-960: a join by the numbers in 2 × 700 prices ended with "Ask for less at once"."""
    monkeypatch.setattr(_table_questions, "MOST_SECONDS", 0.3)
    content = "id,price\n" + "".join(f'{n},"{n + 1000:,}"\n' for n in range(700))
    slow = "SELECT COUNT(*) FROM data a JOIN data b ON to_number(a.price) = to_number(b.price)"
    values = "AS MATERIALIZED (SELECT to_number(price) AS p FROM data)"
    fast = f"WITH a {values}, b {values} SELECT COUNT(*) FROM a JOIN b ON a.p = b.p"

    assert "WITH a AS MATERIALIZED (SELECT" in files.ask("p.csv", content, slow)
    assert _rows(files.ask("p.csv", content, fast))[1:] == ["700"]


def test_a_huge_value_is_refused(files: _Files) -> None:
    answer = files.ask("sales.csv", _SALES, "SELECT length(zeroblob(2000000000))")

    assert answer.startswith("Error: ")


@pytest.mark.parametrize(
    ("line", "is_mentioned"), [("{n} ERROR disk full", True), ("ERROR disk full", False)]
)
def test_lines_that_are_all_different_need_another_question(
    files: _Files, line: str, is_mentioned: bool
) -> None:
    """BB-799: sarvam-105b said that a log has no most frequent error."""
    log = "".join(f"{line.format(n=n)}\n" for n in range(50))
    sql = "SELECT text, COUNT(*) AS n FROM lines GROUP BY text ORDER BY n DESC LIMIT 1"

    answer = files.ask("app.log", log, sql)

    assert ("Almost every line is different" in answer) == is_mentioned


def test_a_long_answer_says_that_it_is_cut(files: _Files) -> None:
    answer = files.ask("n.txt", "x\n" * 5_000, "SELECT number FROM lines")

    assert "Only the first 200 rows are shown" in answer
    assert "save_as" in answer
    assert len(answer) < 8_000


@pytest.mark.parametrize("name", ["data", "sales", "SALES", '"sales.csv"', "'{path}'"])
def test_a_table_answers_to_the_name_of_its_file(files: _Files, name: str) -> None:
    """A model asked for `FROM sales` and `FROM '/home/ann/sales.csv'`."""
    table = name.format(path=files.folder / "sales.csv")

    answer = files.ask("sales.csv", _SALES, f"SELECT COUNT(*) AS n FROM {table}")

    assert _rows(answer) == ["n", "3"]


def test_a_file_whose_name_is_reserved_can_be_read(files: _Files) -> None:
    answer = files.ask("sqlite_master.csv", _SALES, "SELECT COUNT(*) AS n FROM data")

    assert _rows(answer) == ["n", "3"]


def test_only_line_breaks_end_a_line(files: _Files) -> None:
    text = "a\u2028b\x0cc\r\nd\re\n"

    answer = files.ask("lines.log", text, "SELECT COUNT(*) AS n FROM lines")

    assert _rows(answer) == ["n", "3"]


def test_a_question_with_half_a_character_is_refused(files: _Files) -> None:
    answer = files.ask("sales.csv", _SALES, "SELECT '\ud83d'")

    assert answer.startswith("Error")


def test_other_text_answers_to_the_name_data(files: _Files) -> None:
    answer = files.ask("lines.log", "a\nb\n", "SELECT text FROM data WHERE number = 2")

    assert _rows(answer) == ["text", "b"]


def test_a_wrong_name_shows_the_right_ones(files: _Files) -> None:
    answer = files.ask("notes.txt", "a\n", "SELECT * FROM orders")

    assert "no such table: orders" in answer
    assert "lines (number, text)" in answer


def test_a_program_file_is_no_text(files: _Files) -> None:
    assert files.ask("a.bin", bytes(range(256)) * 10, "SELECT 1").startswith("Error")


def test_what_read_file_may_not_open_stays_closed(files: _Files) -> None:
    secret = files.closed / "secret.csv"
    secret.write_text("a,b\nCANARY,1\n")
    paths = [f"../closed/{secret.name}"]
    if os.name != "nt":
        (files.folder / "link.csv").symlink_to(secret)
        paths.append("link.csv")

    for path in paths:
        answer = files.ask(path, None, "SELECT * FROM data")
        assert answer.startswith("Permission Denied")
        assert "CANARY" not in answer


def test_a_file_over_the_size_limit_is_not_loaded(
    files: _Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(PermissionGate, "max_file_size_bytes", property(lambda _gate: 10))

    assert "max_file_size_mb" in files.ask("sales.csv", _SALES, "SELECT 1")


def test_a_missing_file_is_named(files: _Files) -> None:
    assert "does not exist" in files.ask("nope.csv", None, "SELECT 1")


def test_the_definition_says_when_to_use_it() -> None:
    schema: dict[str, Any] = file_query.QUERY_FILE_SCHEMA

    assert schema["input_schema"]["required"] == ["path", "sql"]


@pytest.mark.parametrize(
    ("name", "content", "row"),
    [
        ("t.tsv", "Revenue, net\tRevenue, gross\n1,200\t1,300\n2,500\t9,000\n", "1,200 | 1,300"),
        ("m.csv", "1,5;2,5\n3,5;4,5\n", "1,5 | 2,5"),
        ("u.csv", "Umsatz, netto;Umsatz, brutto\n1,5;2,5\n3,5;4,5\n", "1,5 | 2,5"),
        ("p.csv", "a|b, c\n1|2, 3\n", "1 | 2, 3"),
        ("c.csv", "id,tags\n1,a;b\n2,c;d\n3,e\n", "1 | a;b"),
        ("e.csv", "1,5;2,5\n\n3,5;4,5\n", "3,5 | 4,5"),
    ],
)
def test_regular_commas_in_the_cells_do_not_divide_them(
    files: _Files, name: str, content: str, row: str
) -> None:
    assert row in _rows(files.ask(name, content, "SELECT * FROM data"))


@pytest.mark.parametrize(
    "content",
    [
        '"1,200",3\n950,4\n800,5\n',
        "10:00,ERR,5\n10:01,20,6\n10:02,21,7\n",
        "+3,3\n5,4\n-2,5\n",
        "1.200,x\n5,y\n6,z\n",
        "Ann,12 €\nBo,13 €\nCy,14 €\n",
        "02.01.2026;Ann\n03.01.2026;Bo\n04.01.2026;Cy\n",
    ],
)
def test_a_first_row_of_values_is_not_taken_for_names(files: _Files, content: str) -> None:
    assert "data has 3 rows" in files.ask("a.csv", content, "SELECT COUNT(*) FROM data")


@pytest.mark.parametrize(
    ("names", "row"),
    [
        ("Region,0-17,18-64,65+", "West,10,20,5"),
        ("Customer,0-30,31-90,90+", 'Ann,"1,200",20,5'),
        ("Product,0%,7%,19%", "Tea,1,2,3"),
        ("Item,01.2026,02.2026,03.2026", "Rent,850,850,850"),
        ("Item,10.2026,11.2026,12.2026", "Rent,850,850,850"),
        ("Item;2026-01;2026-02;2026-03", "Rent;850,00;850,00;900,50"),
        ("Name,2026-01-05,2026-01-06", "Ann,ill,there"),
        ("Slot,10:00,11:00", "Mon,3,4"),
        ("Name,2026-01-05,2026-01-06", "Ann,,"),
    ],
)
def test_names_can_look_like_numbers_and_dates(files: _Files, names: str, row: str) -> None:
    """BB-825: after BB-818, a name such as 65+ counted as a value, and its row as data."""
    answer = files.ask("a.csv", f"{names}\n{row}\n{row}\n", "SELECT * FROM data")

    assert "data has 2 rows" in answer
    assert _rows(answer)[0] == " | ".join(re.split("[;,]", names))


@pytest.mark.parametrize("name", ["app_version", "python_version", "versions", "ver", "appVersion"])
def test_versions_are_counted_apart(files: _Files, name: str) -> None:
    content = f"id,{name}\n1,3.1\n2,3.10\n3,3.10\n"
    sql = f"SELECT {name}, COUNT(*) AS n FROM data GROUP BY 1 ORDER BY 2"

    assert _rows(files.ask("a.csv", content, sql))[1:] == ["3.1 | 1", "3.10 | 2"]


def test_a_conversion_is_no_version(files: _Files) -> None:
    sql = "SELECT COUNT(*) AS n FROM data WHERE conversion > 9"

    assert _rows(files.ask("a.csv", "conversion\n10.5\n9.5\n8\n", sql))[1:] == ["2"]


@pytest.mark.parametrize(
    ("sql", "is_mentioned"),
    [
        ("SELECT name, passed / total AS rate FROM data", True),
        ("SELECT name, SUM(passed) / COUNT(*) AS avg FROM data GROUP BY name", True),
        ("SELECT AVG(passed) / 2 AS half FROM data", False),
        ('SELECT "km/h" FROM data', False),
        ("SELECT name /* all */ FROM data -- a/b", False),
    ],
)
def test_only_a_division_is_a_division(files: _Files, sql: str, is_mentioned: bool) -> None:
    answer = files.ask("a.csv", "name,passed,total,km/h\nx,1,2,3\nx,0,4,5\n", sql)

    assert ("drops the rest" in answer) == is_mentioned


def test_equal_texts_in_a_column_are_not_called_different(files: _Files) -> None:
    content = "id,text\n" + "".join(f"{number},same\n" for number in range(30))
    sql = "SELECT text, COUNT(*) AS lines FROM data GROUP BY text"

    assert "Almost" not in files.ask("a.csv", content, sql)


@pytest.mark.parametrize(
    ("row", "count"),
    [("Name,Amount", 0), ("Name,2026", 0), ("Ann,12 €", 1), ("2026-01-05,Ann", 1), ("Ann,3", 1)],
)
def test_a_single_row_is_a_value_if_it_looks_like_one(files: _Files, row: str, count: int) -> None:
    answer = files.ask("a.csv", f"{row}\n", "SELECT * FROM data")

    assert f"data has {count} row" in answer


@pytest.mark.parametrize(
    "sql",
    [
        "SUM(Amount)",
        "AVG(Amount)",
        "ROUND(SUM(Amount * 1.19), 2)",
        "SUM(CASE WHEN Party = 'Ann' THEN Amount ELSE 0 END)",
    ],
)
def test_amounts_for_people_are_not_added_up_as_they_are(files: _Files, sql: str) -> None:
    """BB-829: SUM of "1,23,456.50" and "2,500.00" is 3 for SQLite, and it was saved as a total."""
    content = 'Party,Amount\nAnn,"1,23,456.50"\nBo,80.00\nAnn,"2,500.00"\n'

    answer = files.ask("bank.csv", content, f"SELECT Party, {sql} AS Total FROM data GROUP BY 1")

    assert answer.startswith("Error")
    assert "Use to_number(Amount), which is 123456.5 for '1,23,456.50'" in answer
    total = files.ask("bank.csv", content, "SELECT SUM(to_number(Amount)) AS Total FROM data")
    assert _rows(total) == ["Total", "126036.5"]

    fixed = "SELECT SUM(CAST(REPLACE(Amount, ',', '') AS REAL)) AS Total FROM data"
    assert _rows(files.ask("bank.csv", content, fixed))[1] == "126036.5"


@pytest.mark.parametrize(
    "test",
    [
        "to_number(amount) > '100'",
        "to_number(amount, '.') = '120'",
        "ROUND(ABS(amount), 1) IN ('120', '30')",
        "LENGTH(customer) BETWEEN '1' AND '9'",
    ],
)
def test_a_number_is_not_compared_with_one_in_quotes(files: _Files, test: str) -> None:
    """BB-874: it found nothing, because every number is below every text."""
    refused = files.ask("s.csv", _SALES, f"SELECT customer FROM data WHERE {test}")
    totals = "SELECT customer FROM data GROUP BY customer HAVING SUM(amount) > '100'"

    assert refused.startswith("Error")
    assert "Write the number without quotes" in refused
    assert "SUM gives a number" in files.ask("s.csv", _SALES, totals)


def test_a_number_can_be_compared_with_an_empty_text(files: _Files) -> None:
    kept = files.ask("s.csv", _SALES, "SELECT customer FROM data WHERE to_number(amount) <> ''")
    column = files.ask("s.csv", _SALES, "SELECT customer FROM data WHERE amount > '100'")

    assert "(3 rows)" in kept
    assert "(1 row)" in column


def test_a_wrong_use_of_the_own_functions_is_explained(files: _Files) -> None:
    """BB-870: the answer was "user-defined function raised exception"."""
    parts = files.ask("s.csv", _SALES, "SELECT split_part(customer, ',', '.') FROM data")
    form = files.ask("s.csv", _SALES, "SELECT to_number('1,200', '9,999.99')")

    assert "its third value has to be a whole number" in parts
    assert "REPLACE" in parts
    assert "the sign before the decimals, '.' or ','" in form
    assert "to_number(price) is mostly enough" in form


@pytest.mark.parametrize("test", ["= 500", ">= 500", "IN (500, 503)", "BETWEEN 500 AND 599"])
def test_a_part_of_a_line_is_not_compared_with_a_number(files: _Files, test: str) -> None:
    """BB-829: each part of a line is a text, so ">= 500" was true for every line."""
    log = "".join(f"GET /{status} {status} ok\n" for status in (200, 404, 500, 503))
    part = "split_part(text, ' ', 3)"

    answer = files.ask("a.log", log, f"SELECT COUNT(*) FROM lines WHERE {part} {test}")

    assert answer.startswith("Error")
    assert "CAST(split_part" in answer

    right = f"SELECT COUNT(*) FROM lines WHERE CAST({part} AS INTEGER) >= 500"
    assert _rows(files.ask("a.log", log, right))[1] == "2"


@pytest.mark.parametrize(
    ("sql", "total"),
    [
        ("SELECT SUM(Amount LIKE '%Cr') FROM data", "2"),
        ("SELECT COUNT(Amount) FROM data", "3"),
        ("SELECT MAX(Note) FROM data", "zoo"),
        ("SELECT SUM(Qty) FROM data", "6"),
        (
            "SELECT SUM(CASE WHEN Amount LIKE '%Dr' THEN -1 ELSE 1 END"
            " * CAST(REPLACE(Amount, ',', '') AS REAL)) FROM data",
            "1300",
        ),
    ],
)
def test_other_questions_about_amounts_are_answered(files: _Files, sql: str, total: str) -> None:
    content = 'Amount,Note,Qty\n"1,200.00 Cr",5%,1\n200.00 Dr,zoo,2\n300.00 Cr,ape,3\n'

    assert _rows(files.ask("bank.csv", content, sql))[1] == total


@pytest.mark.parametrize(
    ("sql", "missing"),
    [
        ('SELECT customer FROM data ORDER BY "amout" DESC', "amout"),
        ("SELECT customer FROM data WHERE \"custommer\" = 'Ann'", "custommer"),
        ('SELECT customer FROM data WHERE customer = "Ann"', "Ann"),
    ],
)
def test_a_mistyped_name_in_double_quotes_is_no_text(files: _Files, sql: str, missing: str) -> None:
    """BB-983: with Python 3.11, the rows weren't sorted, or there were none."""
    answer = files.ask("a.csv", "customer,amount\nAnn,5\nBob,7\n", sql)

    assert answer.startswith("Error: no such column")
    assert missing in answer.splitlines()[0]


@pytest.mark.parametrize(
    ("sql", "row"),
    [
        ('SELECT "customer name" FROM data ORDER BY "to pay" DESC LIMIT 1', "Bob"),
        ('SELECT SUM("to pay") AS "a ""b"" `c`" FROM data ORDER BY "a ""b"" `c`"', "12"),
        ('SELECT \'"x"\' FROM data LIMIT 1 -- the "x"', '"x"'),
        ('SELECT d."to pay" FROM "data" AS "d" LIMIT 1', "5"),
    ],
)
def test_names_in_double_quotes_are_found(files: _Files, sql: str, row: str) -> None:
    content = "customer name,to pay\nAnn,5\nBob,7\n"

    assert _rows(files.ask("a.csv", content, sql))[1] == row


@pytest.mark.parametrize("sql", ["SUM(Dalia)", 'SUM("dalia")', "SUM(data.Dalia)"])
def test_a_value_that_is_taken_for_a_column_is_named(files: _Files, sql: str) -> None:
    """BB-832: the model asked for the column Dalia, and then gave the total of everybody."""
    content = "date,customer,amount\n2026-01-01,Ann,5\n2026-01-02,Dalia,7\n"

    answer = files.ask("a.csv", content, f"SELECT {sql} FROM data")

    assert answer.startswith("Error: no such column")
    assert "WHERE customer = 'Dalia'" in answer
    assert "WHERE" not in files.ask("a.csv", content, "SELECT SUM(Goran) FROM data")
