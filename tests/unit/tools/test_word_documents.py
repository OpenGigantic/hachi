"""What ``write_word_document`` puts into a document, and what it refuses."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

docx = pytest.importorskip("docx")


def _write(call: Callable[..., str], file: Path, *content: dict[str, Any]) -> str:
    return call("write_word_document", path=str(file), content=list(content))


def _heading(text: str, **more: Any) -> dict[str, Any]:
    return {"type": "heading", "text": text, **more}


def _paragraph(text: str) -> dict[str, Any]:
    return {"type": "paragraph", "text": text}


def _list(*items: str, **more: Any) -> dict[str, Any]:
    return {"type": "list", "items": [*items], **more}


def _table(*rows: list[Any]) -> dict[str, Any]:
    return {"type": "table", "rows": [*rows]}


def test_a_document_is_read_back_in_order(call: Callable[..., str], tmp_path: Path) -> None:
    file = tmp_path / "report.docx"

    answer = _write(
        call,
        file,
        _heading("Trip to Rome"),
        _paragraph("We leave on Friday."),
        _list("Passport", "Tickets"),
        _table(["Day", "Plan"], ["Sat", "Forum"], ["Sun", 2]),
        _paragraph("See you there."),
    )

    assert str(file) in answer
    assert "1 heading, 2 paragraphs, 1 list, 1 table" in answer
    lines = [line for line in call("read_file", path=str(file)).splitlines() if line]
    start = lines.index("Trip to Rome")
    assert lines[start : start + 8] == [
        *("Trip to Rome", "We leave on Friday.", "Passport", "Tickets"),
        *("Day\tPlan", "Sat\tForum", "Sun\t2", "See you there."),
    ]


def test_headings_and_lists_have_the_styles_that_word_knows(
    call: Callable[..., str], tmp_path: Path
) -> None:
    file = tmp_path / "a.docx"

    _write(
        call,
        file,
        *(_heading("One"), _heading("Two", level=2), _paragraph("Text")),
        *(_list("a"), _list("b", numbered=True)),
    )

    styles = [(part.text, part.style.name) for part in docx.Document(file).paragraphs]
    assert styles == [
        ("One", "Heading 1"),
        ("Two", "Heading 2"),
        ("Text", "Normal"),
        ("a", "List Bullet"),
        ("b", "List Number"),
    ]


def test_each_numbered_list_starts_at_one(call: Callable[..., str], tmp_path: Path) -> None:
    """Word goes on counting in the next list if both have the same definition."""
    file = tmp_path / "a.docx"

    _write(call, file, _list("a", "b", numbered=True), _list("c", numbered=True))

    document = docx.Document(file)
    ids = [part._p.pPr.numPr.numId.val for part in document.paragraphs]
    assert ids[0] == ids[1] != ids[2]
    numbering = document.part.numbering_part.element
    counts = [numbering.num_having_numId(each).abstractNumId.val for each in ids]
    assert counts[0] == counts[1] != counts[2]
    start = "./w:abstractNum[@w:abstractNumId='{}']/w:lvl/w:start/@w:val"
    assert [numbering.xpath(start.format(each)) for each in counts] == [["1"]] * 3


def test_the_header_of_a_table_stands_out_and_is_repeated_on_each_page(
    call: Callable[..., str], tmp_path: Path
) -> None:
    file = tmp_path / "a.docx"

    _write(call, file, _table(["Day", "Plan"], ["Sat", "Forum"]))

    [table] = docx.Document(file).tables
    assert table.style.name != "Normal Table"
    assert [bool(row._tr.xpath("./w:trPr/w:tblHeader")) for row in table.rows] == [True, False]
    [look] = table._tbl.xpath("./w:tblPr/w:tblLook")
    assert look.get(docx.oxml.ns.qn("w:firstRow")) == "1"
    assert [row.cells[0].paragraphs[0].runs[0].bold for row in table.rows] == [True, None]


def test_two_tables_in_a_row_stay_two(call: Callable[..., str], tmp_path: Path) -> None:
    """Word joins tables that have nothing between them."""
    file = tmp_path / "a.docx"

    _write(call, file, _table(["a"]), _table(["b"]))

    body = docx.Document(file).element.body
    names = [part.tag.rpartition("}")[2] for part in body]
    assert names == ["tbl", "p", "tbl", "p", "sectPr"]


def test_an_empty_line_starts_a_new_paragraph(call: Callable[..., str], tmp_path: Path) -> None:
    file = tmp_path / "a.docx"

    answer = _write(call, file, _paragraph("Dear Ann,\n\nThank you.\r\n \r\nBest,\nKim"))

    assert "3 paragraphs" in answer
    texts = [part.text for part in docx.Document(file).paragraphs]
    assert texts == ["Dear Ann,", "Thank you.", "Best,\nKim"]


@pytest.mark.parametrize(
    "text", ["=1+1", "**x**", "<b>x</b> & y", "  x ", "a\tb", "日本 😀", "007"]
)
def test_a_text_stays_the_text_that_it_is(
    call: Callable[..., str], tmp_path: Path, text: str
) -> None:
    file = tmp_path / "a.docx"

    _write(call, file, _paragraph(text), _table([text]))

    document = docx.Document(file)
    assert document.paragraphs[0].text == text
    assert document.tables[0].cell(0, 0).text == text


def test_the_file_names_no_program_as_its_author(call: Callable[..., str], tmp_path: Path) -> None:
    """The library's template says that python-docx wrote it in 2013."""
    file = tmp_path / "a.docx"

    _write(call, file, _paragraph("x"))

    properties = docx.Document(file).core_properties
    assert (properties.author, properties.comments) == ("", "")
    assert abs(properties.created - datetime.now(UTC)) < timedelta(days=1)


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ([], "content"),
        ([_table(["a", "b"], ["1"])], "row 2 has 1 cell, and the first row has 2"),
        ([_table()], "rows"),
        ([_table([])], "no cells"),
        ([_table(["a"] * 64)], "63"),
        ([_list()], "items"),
        ([_paragraph("x"), _paragraph("bell\x07")], "content, part 2"),
        ([_heading("\x00")], "U+0000"),
        ([_list("a", "\x1b[0m")], "U+001B"),
        ([_table(["a"], ["\uffff"])], "U+FFFF"),
        ([_heading("x", level=10)], "content, part 1, level"),
        ([_heading("x", level=0)], "content, part 1, level"),
        ([_heading("")], "content, part 1, text"),
        ([{"type": "picture", "path": "a.png"}], "content, part 1"),
        ([{"type": "paragraph", "txt": "x"}], "content, part 1"),
        (["Dear Ann"], "content, part 1"),
        ([_paragraph("x" * 1_000_001)], "1,000,000"),
        ([_table(*[["a"]] * 10_001)], "10,000"),
        ([_paragraph("a\n\n" * 10_002)], "10,000"),
    ],
    ids=lambda value: str(value)[:40],
)
def test_what_does_not_fit_is_refused_before_anything_is_written(
    call: Callable[..., str], tmp_path: Path, content: list[Any], problem: str
) -> None:
    answer = call("write_word_document", path=str(tmp_path / "new" / "a.docx"), content=content)

    assert answer.startswith("Error")
    assert problem in answer
    assert list(tmp_path.iterdir()) == []
    assert "Nothing to roll back" in call("rollback_changes")
