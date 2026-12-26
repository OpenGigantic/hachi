"""What ``write_excel_workbook`` puts into a workbook, and what it refuses."""

from __future__ import annotations

import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

openpyxl = pytest.importorskip("openpyxl")

_Row = list[Any]


def _write(call: Callable[..., str], file: Path, *rows: _Row, name: str = "Data") -> str:
    return call("write_excel_workbook", path=str(file), sheets=[{"name": name, "rows": [*rows]}])


def _read(file: Path) -> list[_Row]:
    """Return the values of the first sheet, with each formula as it was written."""
    sheet = openpyxl.load_workbook(file).worksheets[0]
    return [list(row) for row in sheet.iter_rows(values_only=True)]


def test_a_budget_comes_back_with_its_numbers_dates_and_sheets(
    call: Callable[..., str], tmp_path: Path
) -> None:
    file = tmp_path / "budget.xlsx"
    costs = [["Item", "Cost", "Paid", "Due"], ["Rent", 1200.5, True, "2026-12-31"]]
    notes = [["Note"], ["Ask about the heating"]]

    answer = call(
        "write_excel_workbook",
        path=str(file),
        sheets=[{"name": "Costs", "rows": costs}, {"name": "Notes", "rows": notes}],
    )

    assert str(file) in answer
    assert "'Costs' with 1 row " in answer
    book = openpyxl.load_workbook(file)
    assert book.sheetnames == ["Costs", "Notes"]
    assert [cell.value for cell in book["Costs"][2]] == [
        *("Rent", 1200.5, True),
        datetime(2026, 12, 31),
    ]
    text = call("read_file", path=str(file))
    assert "Rent\t1200.5\tTrue\t2026-12-31" in text
    assert "Ask about the heating" in text


def test_the_answer_says_what_became_a_number(call: Callable[..., str], tmp_path: Path) -> None:
    rows = [["Item", "Cost", "Due"], ["Rent", 1200, "2026-12-31"], ["Gas", "80", None]]

    answer = _write(call, tmp_path / "a.xlsx", *rows)

    assert "1 number, 1 date, 6 texts" in answer


@pytest.mark.parametrize(
    "text",
    [
        *("=1+1", "+49 170 1234567", "-5", "@name", "=", '=HYPERLINK("https://a.example","x")'),
        *("007", "1-2", "1/2", "3.10", "1e5", "20261226", "123456789012345678", "TRUE", "#N/A"),
        *("2026-02-30", "2026-1-5", "26.12.2026", "12/26/2026", "2026-12", "1899-12-31"),
        *("2026-12-26T10:00:00Z", "2026-12-26T10:00+01:00", "10:30", " x ", "a\tb", "€ 5", "日本"),
    ],
)
def test_a_text_stays_the_text_that_it_is(
    call: Callable[..., str], tmp_path: Path, text: str
) -> None:
    file = tmp_path / "a.xlsx"

    _write(call, file, ["Value"], [text])

    [cell] = openpyxl.load_workbook(file).worksheets[0][2]
    assert (cell.value, cell.data_type) == (text, "s")
    with zipfile.ZipFile(file) as parts:
        assert b"<f>" not in parts.read("xl/worksheets/sheet1.xml")


@pytest.mark.parametrize("text", ["=1+1", "+1", "-1", "@a", "007", "1-2"])
def test_a_text_is_still_one_after_somebody_edits_its_cell(
    call: Callable[..., str], tmp_path: Path, text: str
) -> None:
    """Excel would otherwise read it anew when the person presses Enter."""
    file = tmp_path / "a.xlsx"

    _write(call, file, ["Value"], [text])

    assert openpyxl.load_workbook(file).worksheets[0]["A2"].quotePrefix


@pytest.mark.parametrize(
    ("given", "saved"),
    [
        (0, 0),
        (-12.75, -12.75),
        (123456789012345, 123456789012345),
        (123456789012345678, "123456789012345678"),
        (-1234567890123456, "-1234567890123456"),
        (5 * 10**17, "500000000000000000"),
        (False, False),
        (None, None),
        ("", None),
        ("2026-12-26", datetime(2026, 12, 26)),
        ("2024-02-29", datetime(2024, 2, 29)),
        ("2026-12-26T17:35", datetime(2026, 12, 26, 17, 35)),
        ("2026-12-26 23:59:59", datetime(2026, 12, 26, 23, 59, 59)),
        ("a\r\nb\rc", "a\nb\nc"),
    ],
)
def test_a_value_has_the_type_that_the_caller_gave(
    call: Callable[..., str], tmp_path: Path, given: object, saved: object
) -> None:
    file = tmp_path / "a.xlsx"

    _write(call, file, ["Value", "Other"], [given, "x"])

    [_, [value, _]] = _read(file)
    assert value == saved
    assert type(value) is type(saved)


def test_a_number_that_excel_would_cut_is_announced_as_text(
    call: Callable[..., str], tmp_path: Path
) -> None:
    answer = _write(call, tmp_path / "a.xlsx", ["Id"], [123456789012345678])

    assert "more than 15 digits" in answer


def test_a_long_whole_number_is_shown_with_all_its_digits(
    call: Callable[..., str], tmp_path: Path
) -> None:
    """Excel shows 4006381333931 as 4.00638E+12 in a cell without a format."""
    file = tmp_path / "a.xlsx"

    _write(call, file, ["Code"], [4006381333931])

    assert openpyxl.load_workbook(file).worksheets[0]["A2"].number_format == "0"


def test_the_header_stands_out_and_stays_in_view(call: Callable[..., str], tmp_path: Path) -> None:
    file = tmp_path / "a.xlsx"

    _write(call, file, ["Item", "Cost"], ["Rent", 1200])

    sheet = openpyxl.load_workbook(file).worksheets[0]
    assert sheet.freeze_panes == "A2"
    assert [cell.font.bold for cell in sheet[1]] == [True, True]
    assert [cell.font.bold for cell in sheet[2]] == [False, False]
    assert sheet["A1"].fill.fgColor.rgb != sheet["A2"].fill.fgColor.rgb


def test_columns_are_wide_enough_and_long_texts_wrap(
    call: Callable[..., str], tmp_path: Path
) -> None:
    file = tmp_path / "a.xlsx"
    name, note = "Property tax for the garage", "A long note. " * 40

    _write(call, file, ["Item", "Note", "Day", "日"], [name, note, "2026-12-26", "日本語の長い列"])

    sheet = openpyxl.load_workbook(file).worksheets[0]
    widths = {column: sheet.column_dimensions[column].width for column in "ABCD"}
    assert widths["A"] > len(name)
    assert 40 < widths["B"] < 100
    assert widths["C"] > len("2026-12-26")
    assert widths["D"] > 14
    assert sheet["B2"].alignment.wrap_text
    assert not sheet["A2"].alignment.wrap_text


def test_the_file_names_no_program_as_its_author(call: Callable[..., str], tmp_path: Path) -> None:
    file = tmp_path / "a.xlsx"

    _write(call, file, ["Item"])

    with zipfile.ZipFile(file) as parts:
        assert b"openpyxl" not in parts.read("docProps/core.xml")


@pytest.mark.parametrize(
    ("names", "problem"),
    [
        (["Costs", "costs"], "twice"),
        ([""], "no name"),
        (["  "], "no name"),
        (["2026/27"], "/"),
        (["[a]"], "["),
        (["a:b"], ":"),
        (["'a'"], "'"),
        (["x" * 32], "31"),
        (["😀" * 16], "31"),
        (["History"], "History"),
        (["a\x07"], "U+0007"),
        (["a\nb"], "line break"),
        (["a\tb"], "line break"),
    ],
)
def test_a_sheet_name_that_excel_refuses_is_named(
    call: Callable[..., str], tmp_path: Path, names: list[str], problem: str
) -> None:
    file = tmp_path / "a.xlsx"

    answer = call(
        "write_excel_workbook",
        path=str(file),
        sheets=[{"name": name, "rows": [["a"]]} for name in names],
    )

    assert answer.startswith("Error")
    assert problem in answer
    assert not file.exists()


@pytest.mark.parametrize(
    ("rows", "problem"),
    [
        ([["a", "b"], ["1"]], "row 2 has 1 cell, and the first row has 2"),
        ([["a"], ["1", "2"]], "row 2 has 2 cells, and the first row has 1"),
        ([], "rows"),
        ([[]], "no cells"),
        ([["a"], ["bell\x07"]], "row 2, column 1"),
        ([["a"], ["\x00"]], "U+0000"),
        ([["a"], ["\ufffe"]], "U+FFFE"),
        ([["a"], ["\ud800"]], "U+D800"),
        ([["a"], ["x" * 32_768]], "32,767"),
        ([["a"], [["nested"]]], "row 2, column 1"),
        ([["a"], [{"value": 1}]], "row 2, column 1"),
        ([["a"], [float("nan")]], "row 2, column 1"),
        ([["a"], [float("inf")]], "row 2, column 1"),
        ([["a"], [1.7e308]], "row 2, column 1"),
        ([["a"] * 16_385], "16,384"),
        ([["a"]] * 200_001, "200,000"),
    ],
    ids=str,
)
def test_what_does_not_fit_is_refused_before_anything_is_written(
    call: Callable[..., str], tmp_path: Path, rows: list[_Row], problem: str
) -> None:
    file = tmp_path / "new" / "a.xlsx"

    answer = call("write_excel_workbook", path=str(file), sheets=[{"name": "Data", "rows": rows}])

    assert answer.startswith("Error")
    assert problem in answer
    assert list(tmp_path.iterdir()) == []
    assert "Nothing to roll back" in call("rollback_changes")


@pytest.mark.parametrize("sheets", [[], ["Data"], [{"name": "Data"}], [{"rows": [["a"]]}]])
def test_a_call_without_a_whole_sheet_says_what_is_wrong(
    call: Callable[..., str], tmp_path: Path, sheets: list[object]
) -> None:
    answer = call("write_excel_workbook", path=str(tmp_path / "a.xlsx"), sheets=sheets)

    assert answer.startswith("Error: sheets")
    assert list(tmp_path.iterdir()) == []


def test_a_question_calculates_over_a_new_workbook(
    call: Callable[..., str], tmp_path: Path
) -> None:
    file = tmp_path / "a.xlsx"
    _write(call, file, ["Item", "Cost"], ["Rent", 1200.5], ["Gas", 80])

    assert "1280.5" in call("query_file", path=str(file), sql="SELECT SUM(Cost) FROM data")
