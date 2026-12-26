"""Build a new Word document from headings, paragraphs, lists, and tables."""

from __future__ import annotations

import io
import re
from collections import Counter
from copy import deepcopy
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field, TypeAdapter

from hachi.tools._document_content import (
    DocumentPart,
    UnusableContentError,
    check_rows,
    name_place,
    read_content,
    write_text,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from docx.document import Document
    from docx.text.paragraph import Paragraph as WordParagraph

_BULLETS, _NUMBERS = "List Bullet", "List Number"
_TABLE_STYLE = "Light Grid Accent 1"
_MOST_COLUMNS = 63  # Word calls a document with a wider table damaged.
# Far more than a model writes in one call, and built in seconds.
_MOST_CHARACTERS = 1_000_000
_MOST_PARTS = 10_000
_KINDS = ("heading", "paragraph", "list", "table")
_EMPTY_LINES = re.compile(r"\n(?:[ \t]*\n)+")


class Heading(DocumentPart):
    """A heading. Its level puts it into Word's navigation and into a table of contents."""

    type: Literal["heading"]
    text: str = Field(min_length=1)
    level: int = Field(default=1, ge=1, le=9)


class Paragraph(DocumentPart):
    """A text. An empty line in it starts a new paragraph."""

    type: Literal["paragraph"]
    text: str


class ItemList(DocumentPart):
    """A list with bullets or with numbers."""

    type: Literal["list"]
    items: list[str] = Field(min_length=1)
    numbered: bool = False


class Table(DocumentPart):
    """A table. Its first row is the header."""

    type: Literal["table"]
    rows: list[list[str | int | float | None]] = Field(min_length=1)


Block = Annotated[Heading | Paragraph | ItemList | Table, Field(discriminator="type")]
_CONTENT: TypeAdapter[list[Block]] = TypeAdapter(Annotated[list[Block], Field(min_length=1)])


def build_word_document(content: object) -> tuple[bytes, str]:
    """Return a Word document as the bytes of its file, and what is in it.

    Args:
        content: The blocks from top to bottom, as a model sent them.

    Raises:
        UnusableContentError: If something in it doesn't fit into a document.
    """
    import docx

    blocks = _read(content)
    document = docx.Document()
    _forget_the_template(document)
    numbered = []
    for at, block in enumerate(blocks):
        if isinstance(block, Heading):
            document.add_heading(block.text, block.level)
        elif isinstance(block, Paragraph):
            document.add_paragraph(block.text)
        elif isinstance(block, ItemList):
            style = document.styles[_NUMBERS if block.numbered else _BULLETS]
            items = [document.add_paragraph(item, style) for item in block.items]
            if block.numbered:
                numbered.append(items)
        else:
            _add_table(document, block)
            # Word joins two tables without a paragraph between them, and needs one at the end.
            if at + 1 == len(blocks) or isinstance(blocks[at + 1], Table):
                document.add_paragraph()
    _count_each_list_from_one(document, numbered)
    file = io.BytesIO()
    document.save(file)
    return file.getvalue(), _describe(blocks)


def _read(content: object) -> list[Block]:
    given = read_content(_CONTENT, content, "content", _KINDS)
    blocks = [
        block for at, part in enumerate(given) for block in _clean(part, name_place("content", at))
    ]
    texts = [text for block in blocks for text in _list_texts(block)]
    if len(texts) > _MOST_PARTS:
        raise UnusableContentError(
            "content",
            f"has {len(texts):,} paragraphs, items, and cells. At most {_MOST_PARTS:,} fit into "
            "one document.",
        )
    size = sum(map(len, texts))
    if size > _MOST_CHARACTERS:
        raise UnusableContentError(
            "content",
            f"has {size:,} characters. At most {_MOST_CHARACTERS:,} fit into one document.",
        )
    return blocks


def _list_texts(block: Block) -> list[str]:
    if isinstance(block, ItemList):
        return block.items
    if isinstance(block, Table):
        return [_write_cell(cell) for row in block.rows for cell in row]
    return [block.text]


def _write_cell(cell: str | float | None) -> str:
    return "" if cell is None else str(cell)


def _clean(block: Block, place: str) -> list[Block]:
    """Return *block* with texts that Word can hold, one for each paragraph, or refuse it."""
    if isinstance(block, ItemList):
        items = [write_text(item, f"{place}, item {n}") for n, item in enumerate(block.items, 1)]
        return [block.model_copy(update={"items": items})]
    if isinstance(block, Table):
        check_rows(block.rows, place, _MOST_COLUMNS)
        rows = [
            [
                write_text(_write_cell(cell), f"{place}, row {row}, column {column}")
                for column, cell in enumerate(cells, 1)
            ]
            for row, cells in enumerate(block.rows, 1)
        ]
        return [block.model_copy(update={"rows": rows})]
    text = write_text(block.text, place).strip("\n")
    texts = _EMPTY_LINES.split(text) if isinstance(block, Paragraph) else [text]
    return [block.model_copy(update={"text": each}) for each in texts]


def _forget_the_template(document: Document) -> None:
    """Remove what the library's own template says about the author, the date, and the language.

    A text without a language gets the one that Word finds for it. The template calls every
    text English, and Word would underline each word of another language.
    """
    properties = document.core_properties
    properties.author = properties.comments = ""
    properties.created = properties.modified = datetime.now(UTC)
    for language in document.styles.element.xpath(".//w:lang"):
        language.getparent().remove(language)


def _count_each_list_from_one(document: Document, lists: Sequence[Sequence[WordParagraph]]) -> None:
    """Give each numbered list a count of its own.

    All lists with a style share the count of that style, so a second list would go on where
    the first one ended. Each one gets a copy of the whole definition, because the preview of
    macOS overlooks a new start for the shared one.
    """
    from docx.oxml.ns import qn

    numbering = document.part.numbering_part.element
    counts = {each.numId: each for each in numbering.num_lst}
    shared = counts[document.styles[_NUMBERS].element.pPr.numPr.numId.val]
    key = qn("w:abstractNumId")
    definitions = {int(each.get(key)): each for each in numbering.iterchildren(qn("w:abstractNum"))}
    pattern = deepcopy(definitions[shared.abstractNumId.val])
    # These tie the definition to the style, and to its other copies.
    for tie in list(pattern.iter(qn("w:nsid"), qn("w:tmpl"), qn("w:pStyle"))):
        tie.getparent().remove(tie)
    last_definition, last_count = definitions[max(definitions)], counts[max(counts)]
    for offset, paragraphs in enumerate(lists, 1):
        definition, count = deepcopy(pattern), deepcopy(shared)
        definition.set(key, str(max(definitions) + offset))
        count.abstractNumId.val, count.numId = max(definitions) + offset, max(counts) + offset
        last_definition.addnext(definition)
        last_count.addnext(count)
        last_definition, last_count = definition, count
        for paragraph in paragraphs:
            number = paragraph._p.get_or_add_pPr().get_or_add_numPr()
            number.get_or_add_ilvl().val = 0
            number.get_or_add_numId().val = count.numId


def _add_table(document: Document, block: Table) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    table = document.add_table(len(block.rows), len(block.rows[0]), _TABLE_STYLE)
    for row, cells in zip(table.rows, block.rows, strict=True):
        for cell, value in zip(row.cells, cells, strict=True):
            cell.text = _write_cell(value)
    header = table.rows[0]
    header._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))  # Repeats it on each page.
    # The style makes the header bold, and some viewers don't know the styles of tables.
    for run in (run for cell in header.cells for run in cell.paragraphs[0].runs):
        run.bold = True
    for look in table._tbl.xpath("./w:tblPr/w:tblLook"):
        look.set(qn("w:firstColumn"), "0")  # The style would make the first column bold too.


def _describe(blocks: Sequence[Block]) -> str:
    counts: Counter[str] = Counter(block.type for block in blocks)
    return ", ".join(
        f"{count} {kind}{'' if count == 1 else 's'}" for kind in _KINDS if (count := counts[kind])
    )
