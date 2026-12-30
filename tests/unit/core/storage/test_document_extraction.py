"""Text extraction from real PDF, DOCX, and XLSX files.

The parsers come with the `files` extra, so these tests skip without it. The
`optional-extras` job in CI installs every extra and runs them.
"""

from __future__ import annotations

import io

import pytest

from hachi.core.storage import _build_extractor_chain, find_extractor

_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _extract(data: bytes, media_type: str) -> str:
    extractor = find_extractor(_build_extractor_chain(), media_type)
    assert extractor is not None, f"no extractor for {media_type}"
    return extractor.extract(io.BytesIO(data), media_type)


def _pdf(*page_texts: str) -> bytes:
    """Build a PDF with one line of text on each page and a valid xref table."""
    page_ids = [4 + 2 * index for index in range(len(page_texts))]
    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for page_id, text in zip(page_ids, page_texts, strict=True):
        content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {page_id + 1} 0 R >>"
        )
        objects.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream")

    body = b"%PDF-1.4\n"
    offsets = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{obj}\nendobj\n".encode("ascii")
    xref = "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    size = len(objects) + 1
    trailer = (
        f"xref\n0 {size}\n0000000000 65535 f \n{xref}"
        f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{len(body)}\n%%EOF\n"
    )
    return body + trailer.encode("ascii")


def test_pdf_text_is_extracted_from_every_page_in_order() -> None:
    pytest.importorskip("pypdf")

    text = _extract(_pdf("Invoice 42", "Total due 90 EUR"), "application/pdf")

    assert text.splitlines() == ["Invoice 42", "Total due 90 EUR"]


def test_docx_paragraphs_are_extracted() -> None:
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("Meeting notes")
    document.add_paragraph("Ship on Thursday")
    buffer = io.BytesIO()
    document.save(buffer)

    text = _extract(buffer.getvalue(), _DOCX)

    assert text.splitlines() == ["Meeting notes", "Ship on Thursday"]


def test_xlsx_cells_are_extracted_by_sheet() -> None:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    workbook.active.title = "Costs"
    workbook.active.append(["item", "price"])
    workbook.active.append(["disk", 90])
    buffer = io.BytesIO()
    workbook.save(buffer)

    text = _extract(buffer.getvalue(), _XLSX)

    assert text.splitlines() == ["# Sheet: Costs", "item\tprice", "disk\t90"]


def test_docx_tables_are_extracted_where_they_stand() -> None:
    """BB-458: only the paragraphs were read, so a table's content was lost."""
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("Costs")
    table = document.add_table(rows=2, cols=2)
    for cell, text in zip(table._cells, ["item", "price", "disk", "90"], strict=True):
        cell.text = text
    document.add_paragraph("Approved")
    buffer = io.BytesIO()
    document.save(buffer)

    text = _extract(buffer.getvalue(), _DOCX)

    assert text.splitlines() == ["Costs", "item\tprice", "disk\t90", "Approved"]
