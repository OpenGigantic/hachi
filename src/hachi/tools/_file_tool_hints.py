"""Name the file tool that does what a refused command was meant to do."""

from __future__ import annotations

import re

_DOCUMENT_WORDS = re.compile(
    r"pdf|docx|xlsx|openpyxl|reportlab|weasyprint|pandoc|libreoffice|soffice|enscript|groff",
    re.IGNORECASE,
)
_CALCULATE = (
    "query_file counts, sums, sorts, and filters what is in a file, and finds duplicates. "
    "save_query_result puts what it finds into another file."
)
_WRITE_DOCUMENT = (
    "Don't look for other programs. For a new Word document or PDF, save a .html file with "
    "write_file, which Word opens and a browser prints as a PDF. For a spreadsheet, save a .csv "
    "file, which Excel opens. Then tell the user so. read_file reads the text of a document."
)


def suggest_file_tool(command: str) -> str:
    """Return a sentence about the file tool that fits *command*.

    A model that isn't told gives up, or tries one program after the other (BB-791).
    """
    return _WRITE_DOCUMENT if _DOCUMENT_WORDS.search(command) else _CALCULATE
