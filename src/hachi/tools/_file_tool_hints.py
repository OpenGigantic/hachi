"""Name the file tool that does what a refused command was meant to do."""

from __future__ import annotations

import re

_DOCUMENT_WORDS = re.compile(
    r"pdf|docx|xlsx|openpyxl|reportlab|weasyprint|pandoc|libreoffice|soffice|enscript|groff",
    re.IGNORECASE,
)
_PROGRAMS_THAT_LIST = re.compile(r"\s*(?:ls|find|dir|tree|du|stat|locate|mdfind)\b")
_PROGRAMS_FOR_FILES = re.compile(r"\s*(?:rm|mv|cp|open|git|mkdir|rmdir|chmod|trash)\b")
# The program that a command starts with, also after another command, but not behind a pipe.
_PROGRAMS_FOR_TEXT = re.compile(
    r"(?:^|&&|\|\||[;(]|\bdo\b)\s*(?:\w+=\S*\s+)*(?:\S*/)?"
    r"(?:awk|sed|sort|uniq|wc|cut|tr|grep|egrep|cat|head|tail|comm|diff|join|paste|jq|perl|ruby|"
    r"python[0-9.]*(?!\S*\s+-m\b)|csvsql|sqlite3)\b",
    re.MULTILINE,
)
# Such as sed -i and perl -pi, also behind find -exec or in a loop, but not perl -MList::Util.
_REPLACES = re.compile(r"\b(?:sed|perl)\b(?:\s+-\w+)*?\s+(?:-(?![MmI])\w*i|--in-place)")
_REPLACE = (
    "edit_file replaces a text in a file and leaves everything else as it is, with replace_all "
    "in every place. Call it once for each file."
)
# Such as echo >> list.csv, or the same in Python.
_APPENDS = re.compile(r"^\s*(?:echo|printf)\b[^|]*>>|\bopen\([^)]*,\s*['\"]a")
_APPEND = (
    "To add lines at the end of a file, read the file, and call edit_file with its last line as "
    "old_text, and with that line and the new ones as new_text."
)
_LIST = "find_files finds files by name, or by words in them."
_CALCULATE = (
    "query_file counts, sums, sorts, filters, and compares what is in files, and finds "
    'duplicates. One question can read several files of a folder: SELECT * FROM "a.csv" UNION '
    'ALL SELECT * FROM "b.csv". With save_as, it saves what it finds as a file, so call it '
    "once for each file that you need."
)
_WRITE_DOCUMENT = (
    "Don't look for other programs. For a new Word document or PDF, save a .html file with "
    "write_file, which Word opens and a browser prints as a PDF. For a spreadsheet, save a .csv "
    "file, which Excel opens. Then tell the user so. read_file reads the text of a document."
)


def suggest_file_tool(command: str) -> str:
    """Return a sentence about the file tool that fits *command*, or an empty text.

    A model that isn't told gives up, or tries one program after the other (BB-791).
    """
    if _REPLACES.search(command):
        return _REPLACE
    if _APPENDS.search(command):
        return _APPEND
    if _PROGRAMS_THAT_LIST.match(command):
        return _LIST
    if _PROGRAMS_FOR_FILES.match(command):
        return ""
    if _DOCUMENT_WORDS.search(command):
        return _WRITE_DOCUMENT
    return _CALCULATE if _PROGRAMS_FOR_TEXT.search(command) else ""
