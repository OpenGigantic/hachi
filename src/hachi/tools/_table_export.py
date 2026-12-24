"""Turn the rows that a question finds into the text of a file, with each value as it was."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.tools._file_table import QueryError, is_missing, write_value

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hachi.tools._file_table import Finding, Table

_TABLE_SUFFIXES = frozenset({".csv", ".tsv"})
_LINE = "text"  # The column of the table lines.


@dataclass(frozen=True, slots=True)
class Export:
    """The text of a file, and what it holds.

    Attributes:
        text: The text, with a line feed after each row.
        count: How many rows it holds, without the names of the columns.
        is_table: Whether it holds rows with columns, and not whole lines.
        has_names: Whether the names of the columns come first.
    """

    text: str
    count: int
    is_table: bool
    has_names: bool

    def describe(self) -> str:
        """Return how much was found, without a word from the file."""
        noun = "row" if self.is_table else "line"
        plural = "" if self.count == 1 else "s"
        names = " below their column names" if self.has_names else ""
        return f"{self.count} {noun}{plural}{names}"


def export(finding: Finding, suffix: str, most_bytes: int) -> Export:
    """Return every row of *finding* as text for a file.

    One column becomes plain lines, unless it is a column of a table. A number that was read
    from the file is written as it was there, such as ``80.50``.

    Args:
        finding: The question, still open.
        suffix: The ending of the file's name, in lower case.
        most_bytes: The most that the file may hold.

    Raises:
        QueryError: If nothing is found, or it doesn't fit into such a file.
    """
    columns = finding.columns
    is_table = suffix in _TABLE_SUFFIXES and not _holds_lines(columns, finding.tables)
    if len(columns) > 1 and not is_table:
        raise QueryError(
            "Several columns need a file that ends with .csv or .tsv. For another file, join "
            "them to one text with ||. Nothing was saved.",
            finding.described,
        )
    has_names = is_table and not _are_unnamed(columns, finding.tables)
    separator = "\t" if suffix == ".tsv" else _find_separator(finding.tables)
    out = io.StringIO()
    writer = csv.writer(out, delimiter=separator, lineterminator="\n")
    if has_names:
        writer.writerow(columns)
    originals = _read_originals(columns, finding.tables)
    count = 0
    for row in finding.cursor:
        count += 1
        cells = [
            known[value] if value in known else write_value(value)
            for known, value in zip(originals, row, strict=True)
        ]
        if is_table:
            writer.writerow(cells)
        else:
            out.write(f"{cells[0]}\n")
        if out.tell() > most_bytes:
            raise QueryError(
                "The result is too large for one file. Ask for less. Nothing was saved.",
                finding.described,
            )
    if not count:
        raise QueryError("No row matches. Nothing was saved.", finding.described)
    return Export(out.getvalue(), count, is_table, has_names)


def _holds_lines(columns: Sequence[str], tables: Sequence[Table]) -> bool:
    """Return whether the rows are whole lines, which hold their separators already."""
    is_a_column = any(column.name.lower() == _LINE for table in tables for column in table.columns)
    return [name.lower() for name in columns] == [_LINE] and not is_a_column


def _are_unnamed(columns: Sequence[str], tables: Sequence[Table]) -> bool:
    """Return whether the columns have no names in the file, but only those that Hachi gave."""
    given = {column.name for table in tables if not table.has_names for column in table.columns}
    return set(columns) <= given


def _find_separator(tables: Sequence[Table]) -> str:
    return tables[0].separator if tables else ","


def _read_originals(columns: Sequence[str], tables: Sequence[Table]) -> list[dict[object, str]]:
    """Return for each column how the file writes its numbers and its missing values.

    SQLite calculates with ``80.50`` as 80.5, and that isn't how it should be saved. If the
    file marks missing values in several ways, they are saved as empty.
    """
    known: dict[str, dict[object, str]] = {name.lower(): {} for name in columns}
    for table in tables:
        wanted = [
            (place, known[column.name.lower()])
            for place, column in enumerate(table.columns)
            if column.is_number and column.name.lower() in known
        ]
        for cells in table.cells() if wanted else ():
            for place, texts in wanted:
                cell = cells[place]
                if not is_missing(cell):
                    texts.setdefault(_read_number(cell), cell)
                elif texts.setdefault(None, cell) != cell:
                    texts[None] = ""
    return [known[name.lower()] for name in columns]


def _read_number(cell: str) -> int | float:
    return int(cell) if cell.lstrip("-").isdigit() else float(cell)
