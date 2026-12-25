"""Lead a question about the lines of a table to its columns.

Each file has a table with its lines. If the file is a table itself, its lines have the heading
among them, and cells in quotes, so a question that takes them apart easily counts too much.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._file_table import show_name

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Sequence

    from hachi.tools._file_table import Table

_TAKES_APART = re.compile(
    r"\bsplit_part\s*\(\s*(?:\w+\s*\.\s*)?text\s*,\s*'([^'])'\s*,\s*([0-9]+)\s*\)", re.IGNORECASE
)
_LEAVES_OUT_THE_HEADING = re.compile(r"\bnumber\s*(?:>\s*1|>=\s*2|<>\s*1|!=\s*1)\b", re.IGNORECASE)
_USE_THE_COLUMN = (
    "{part} is the column {column} of the table {table}. Write SELECT ... FROM {table}, which "
    "leaves out the heading and reads cells in quotes."
)


def find_split_table(db: sqlite3.Connection, sql: str, table: Table) -> str:
    """Return the column that a question makes of the lines of a table, or an empty text.

    Args:
        db: The database with the tables.
        sql: The question.
        table: The table in the same file as the lines.
    """
    has_numbers = any(
        column.is_number or column.is_amount or column.has_words for column in table.columns
    )
    if table.heading is None or not has_numbers:  # Without numbers, the heading can be a row.
        return ""
    has_quotes = db.execute("SELECT 1 FROM lines WHERE instr(text, '\"')").fetchone()
    if _LEAVES_OUT_THE_HEADING.search(sql) and not has_quotes:
        return ""
    for part in _TAKES_APART.finditer(sql):
        place = int(part[2])
        if part[1] == table.separator and 0 < place <= len(table.columns):
            column = show_name(table.columns[place - 1].name)
            name = show_name(table.name)
            return _USE_THE_COLUMN.format(part=part[0], column=column, table=name)
    return ""


def find_table_with(column: str, tables: Sequence[Table]) -> str:
    """Return a sentence about the table that has a column, or an empty text.

    Args:
        column: The name of a column that a question looked for in another table.
        tables: The tables that the question can read.
    """
    for table in tables:
        if any(each.name.lower() == column.lower() for each in table.columns):
            return f". It is a column of the table {show_name(table.name)}, so write FROM it."
    return ""
