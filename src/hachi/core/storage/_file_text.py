"""Read the text of a file, or say why it has none that Hachi can read.

Attachments and the ``read_file`` tool both read documents here, so the person and the
model are given the same reason, with what to do about it.
"""

from __future__ import annotations

import codecs
import io
import logging
from datetime import datetime, time
from types import MappingProxyType
from typing import TYPE_CHECKING

from hachi.core.config import install_command
from hachi.core.errors import HachiError
from hachi.core.storage._files import _build_extractor_chain, find_extractor

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from typing import IO

    from docx.document import Document
    from openpyxl import Workbook

logger = logging.getLogger(__name__)

_UNKNOWN_TYPE = "application/octet-stream"
_PDF = "application/pdf"
_WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_EXCEL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_DOCUMENTS: Mapping[str, str] = MappingProxyType(
    {
        _PDF: "PDF",
        _WORD: "Word",
        "application/msword": "Word",
        _EXCEL: "Excel",
        "application/vnd.ms-excel": "Excel",
    }
)
# The formats that the view_image tool can show to a model.
_PICTURES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})

_TYPE_BY_SUFFIX: Mapping[str, str] = MappingProxyType(
    {
        ".txt": "text/plain",
        ".log": "text/plain",
        ".md": "text/markdown",
        ".csv": "text/csv",
        ".json": "application/json",
        ".yaml": "application/x-yaml",
        ".yml": "application/x-yaml",
        ".toml": "application/toml",
        ".py": "text/x-python",
        ".js": "text/x-javascript",
        ".jsx": "text/x-javascript",
        ".ts": "text/x-typescript",
        ".tsx": "text/x-typescript",
        ".java": "text/x-java-source",
        ".c": "text/x-c",
        ".cpp": "text/x-c++",
        ".rs": "text/x-rust",
        ".go": "text/x-go",
        ".rb": "text/x-ruby",
        ".sh": "text/x-shellscript",
        ".html": "text/html",
        ".htm": "text/html",
        ".pdf": _PDF,
        ".docx": _WORD,
        ".doc": "application/msword",
        ".xlsx": _EXCEL,
        ".xls": "application/vnd.ms-excel",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
    }
)

_HEAD_BYTES = 8_192
_LINE_CHARS = 65_536
_OVERLAP_CHARS = 200
# How an Office file from before 2007 starts, and any Office file with a password.
_OLD_OFFICE_MARK = bytes.fromhex("D0CF11E0A1B11AE1")
# Text in an old encoding has some bytes that aren't UTF-8. In other files, most aren't.
_MAX_UNDECODABLE_SHARE = 0.3
_UTF_16_MARKS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


# What a byte that isn't UTF-8 means in the files of older Windows programs in Europe. The
# "surrogateescape" way of decoding turns such a byte into the character on the left.
_OLDER_TEXT = MappingProxyType(
    {0xDC00 + byte: bytes([byte]).decode("cp1252", errors="replace") for byte in range(128, 256)}
)


class UnreadableFileError(HachiError):
    """A file has no text that Hachi can read. The message says why and what to do."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason, code="storage.unreadable_file", http_status=422)


class DamagedFileError(UnreadableFileError):
    """A document is of a kind that Hachi reads, but its parser couldn't open it."""


class MissingReaderError(UnreadableFileError):
    """The part of Hachi that reads such documents isn't installed."""


def resolve_media_type(name: str, claimed: str = "") -> str:
    """Return the media type of a file, by its name if the name tells it.

    Args:
        name: The file's name.
        claimed: The type that a browser or another client gave. Browsers call a ``.ts``
            file a video, and don't know a ``.log`` file.
    """
    _, dot, suffix = name.rpartition(".")
    known = _TYPE_BY_SUFFIX.get(f"{dot}{suffix}".lower())
    return known or claimed.partition(";")[0].strip().lower() or _UNKNOWN_TYPE


def is_document(media_type: str) -> bool:
    """Return whether a file of this type needs a parser to become text."""
    return media_type in _DOCUMENTS


def is_picture(media_type: str) -> bool:
    """Return whether the model can look at a file of this type with ``view_image``."""
    return media_type in _PICTURES


def describe_readable_files() -> str:
    """Say which documents Hachi can read, and how to add the others, for ``hachi doctor``."""
    chain = _build_extractor_chain()
    kinds = [_PDF, _WORD, _EXCEL]
    readable = [_DOCUMENTS[kind] for kind in kinds if find_extractor(chain, kind)]
    missing = [_DOCUMENTS[kind] for kind in kinds if not find_extractor(chain, kind)]
    can_read = ", ".join(["text", *readable])
    if not missing:
        return can_read
    return f"{can_read}; for {', '.join(missing)} run: {install_command('files')}"


def decode_text(data: bytes) -> str:
    """Return the text in *data*, also if an older Windows program wrote it."""
    if data.startswith(_UTF_16_MARKS):
        return data.decode("utf-16", errors="replace")
    if not _is_text(data[:_HEAD_BYTES]):
        return data.decode("utf-8", errors="replace")
    return data.decode("utf-8", errors="surrogateescape").translate(_OLDER_TEXT)


def extract_text(data: IO[bytes], media_type: str) -> str:
    """Return the text of a file.

    A file of an unknown type is read if its content is text.

    Args:
        data: The file, open for reading at its start.
        media_type: Its type, from :func:`resolve_media_type`.

    Raises:
        UnreadableFileError: If the file has no text that Hachi can read.
        DamagedFileError: If the document can't be opened.
    """
    head = data.read(_HEAD_BYTES)
    data.seek(0)
    if not head:
        raise UnreadableFileError("This file is empty.")
    if is_document(media_type):
        text = _read_document(data, media_type, head)
    elif head.startswith(_UTF_16_MARKS) or _is_text(head):
        text = decode_text(data.read())
    else:
        raise UnreadableFileError(
            "Hachi can't read this kind of file. It reads text, PDF, Word, and Excel files, "
            "and PNG, JPEG, GIF, and WebP pictures."
        )
    if not text.strip():
        raise UnreadableFileError(
            "This file has no text. If it's a scan, attach its pages as PNG or JPEG pictures."
        )
    return text


def read_lines(data: IO[bytes], media_type: str) -> Iterator[str]:
    """Yield the lines of a file. Only a document is held in memory as a whole.

    A line of more than 65,536 characters comes in several parts. Each starts with the end of
    the part before, so a word is always whole in one of them.

    Args:
        data: The file, open for reading at its start.
        media_type: Its type, from :func:`resolve_media_type`.

    Raises:
        UnreadableFileError: If the file has no text that Hachi can read.
    """
    head = data.read(_HEAD_BYTES)
    data.seek(0)
    is_utf_16 = head.startswith(_UTF_16_MARKS)
    if is_document(media_type) or not (is_utf_16 or _is_text(head)):
        yield from extract_text(data, media_type).splitlines() if head else ()
        return
    encoding, errors = ("utf-16", "replace") if is_utf_16 else ("utf-8", "surrogateescape")
    with io.TextIOWrapper(data, encoding=encoding, errors=errors) as text:
        end = ""
        for part in iter(lambda: text.readline(_LINE_CHARS), ""):
            yield (end + part).translate(_OLDER_TEXT)
            end = "" if part.endswith("\n") else part[-_OVERLAP_CHARS:]


def write_cell(value: object) -> str:
    """Return a cell of a workbook as text on one line.

    Excel keeps a day as midnight of that day, so midnight is left out. A line break must not
    look like the next row.
    """
    if value is None:
        return ""
    if isinstance(value, datetime) and value.time() == time.min:
        return value.date().isoformat()
    return " ".join(str(value).split())


def read_workbook_text(workbook: Workbook) -> str:
    """Return the text of a workbook, with each row on its own line and tabs between cells."""
    lines = []
    for sheet in workbook.worksheets:
        lines.append(f"# Sheet: {sheet.title}")
        for row in sheet.iter_rows(values_only=True):
            lines.append("\t".join(write_cell(value) for value in row))
    return "\n".join(lines)


def read_word_text(document: Document) -> str:
    """Return the text of a Word document, with each row of a table on its own line."""
    return "\n".join(_read_blocks(document))


def _read_blocks(document: Document) -> Iterator[str]:
    from docx.table import Table

    for block in document.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                yield "\t".join(cell.text for cell in row.cells)
        else:
            yield block.text


def _is_text(head: bytes) -> bool:
    undecodable = head.decode("utf-8", errors="replace").count("\ufffd")
    return b"\0" not in head and undecodable <= len(head) * _MAX_UNDECODABLE_SHARE


def _read_document(data: IO[bytes], media_type: str, head: bytes) -> str:
    kind = _DOCUMENTS[media_type]
    if head.startswith(_OLD_OFFICE_MARK):
        raise UnreadableFileError(
            f"This {kind} file is in an old format or has a password. "
            "Save a copy as .docx or .xlsx without a password."
        )
    extractor = find_extractor(_build_extractor_chain(), media_type)
    if extractor is None:
        raise MissingReaderError(
            f"Hachi can't read {kind} files yet. "
            f"Run `{install_command('files')}` and restart Hachi."
        )
    try:
        return extractor.extract(data, media_type)
    except Exception as exc:  # Boundary: a parser raises errors of any type for a bad file.
        logger.info("Could not read a %s file", kind, exc_info=True)
        # pypdf is optional, so its error can't be imported to compare with.
        if type(exc).__name__ == "FileNotDecryptedError":
            raise DamagedFileError("This PDF has a password. Save a copy without one.") from exc
        raise DamagedFileError(f"This {kind} file is damaged or incomplete.") from exc
