"""Turn the rows that a question finds into the text of a file."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.tools._file_table import write_value
from hachi.tools._table_origins import find_origins
from hachi.tools._table_questions import MIXED_COLUMNS, QueryError

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    from hachi.tools._file_table import Table
    from hachi.tools._table_origins import Origins
    from hachi.tools._table_questions import Finding

_TABLE_SUFFIXES = frozenset({".csv", ".tsv"})
_GLUED_COLUMNS = re.compile(r"\|\|\s*'[,;\t]'\s*\|\|")


@dataclass(frozen=True, slots=True)
class Layout:
    """What the new file looks like.

    Attributes:
        suffix: The ending of its name, in lower case.
        old_suffix: The ending of the name of the file that the rows come from.
        line_end: What is after each row.
        most_bytes: The most that it may hold.
    """

    suffix: str
    old_suffix: str
    line_end: str
    most_bytes: int

    def choose_separator(self, tables: Sequence[Table]) -> str:
        """Return the separator of the old file, or the usual one for another kind of file."""
        if self.suffix == self.old_suffix and tables:
            return tables[0].separator
        return "\t" if self.suffix == ".tsv" else ","


@dataclass(frozen=True, slots=True)
class Export:
    """The text of a file, and what it holds.

    Attributes:
        text: The text, with a line end after each row.
        count: How many rows it holds, without the names of the columns.
        is_table: Whether it holds rows with columns, and not whole lines.
        has_names: Whether the names of the columns come first.
        is_unsure: Whether some values are in the old file in more than one way.
        loses_marks: Whether a mark such as ``n/a`` became an empty cell.
    """

    text: str
    count: int
    is_table: bool
    has_names: bool = False
    is_unsure: bool = False
    loses_marks: bool = False

    def describe(self, target: object) -> str:
        """Return what is in *target* now, without a word from the file."""
        names = " below their column names" if self.has_names else ""
        saved = _count(self.count, "row" if self.is_table else "line")
        spelling = (
            " Some values were written in more than one way, such as 5 and 5.0, or - and n/a. They "
            "count as the same, and one way of writing was kept."
        )
        marks = " A mark for a missing value, such as n/a, can be an empty cell now."
        return (
            f"Saved {saved}{names} in '{target}'.{spelling if self.is_unsure else ''}"
            f"{marks if self.loses_marks else ''}"
        )


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def export(finding: Finding, layout: Layout) -> Export:
    """Return every row of *finding* as text for a file.

    What the question doesn't calculate is written as it was in the file, such as ``80.50``.
    Whole lines stay lines, also in a CSV file. Other rows become a table there.

    Args:
        finding: The question, still open.
        layout: What the new file looks like.

    Raises:
        QueryError: If nothing is found, or it doesn't fit into such a file.
    """
    if finding.mixes_columns:
        raise QueryError(f"{MIXED_COLUMNS} Nothing was saved.", finding.described)
    has_columns = layout.suffix in _TABLE_SUFFIXES
    if has_columns and _holds_lines(finding, layout):
        _check_separators(finding, layout)
        has_columns = False
    if has_columns:
        result = _export_table(finding, layout)
    elif len(finding.columns) == 1:
        lines = (f"{write_value(value)}{layout.line_end}" for (value,) in finding.cursor)
        text, count = _join(lines, finding, layout)
        result = Export(text, count, is_table=False)
    else:
        raise QueryError(
            "Several columns need a file that ends with .csv or .tsv. For another file, join "
            "them to one text with ||. Nothing was saved.",
            finding.described,
        )
    if not result.count:
        raise QueryError("No row matches. Nothing was saved.", finding.described)
    return result


def count_source(finding: Finding) -> str:
    """Return a sentence with the size of what was read, so that the model can compare."""
    sizes = [_count(table.count, "row") for table in finding.used_tables]
    sizes += [_count(finding.count_lines(name)[0], "line") for name in finding.used_line_tables]
    if len(sizes) > 1:
        return f" The sources have {', '.join(sizes[:-1])} and {sizes[-1]}."
    return f" The source has {sizes[0]}." if sizes else ""


def _holds_lines(finding: Finding, layout: Layout) -> bool:
    """Return whether the answer is lines of a table, which hold their separators already."""
    comes_from_a_table = bool(finding.tables) or layout.old_suffix in _TABLE_SUFFIXES
    if len(finding.columns) != 1 or not comes_from_a_table or not finding.used_line_tables:
        return False
    name = finding.columns[0].lower()
    columns = {column.name.lower() for table in finding.used_tables for column in table.columns}
    return not finding.used_tables or (name == "text" and name not in columns)


def _check_separators(finding: Finding, layout: Layout) -> None:
    """Refuse to save lines in a table with other separators, such as those of a workbook."""
    tables = finding.tables
    if tables and layout.choose_separator(tables) != tables[0].separator:
        raise QueryError(
            "The lines have other separators than such a file. SELECT * FROM data takes the rows "
            "instead, and SELECT DISTINCT * FROM data each one once. Nothing was saved.",
            finding.described,
        )


def _export_table(finding: Finding, layout: Layout) -> Export:
    if len(finding.columns) == 1 and _GLUED_COLUMNS.search(finding.sql):
        raise QueryError(
            "The columns would end up in one cell. Ask for them one by one, such as "
            "SELECT a, b, and leave the separators to Hachi. Nothing was saved.",
            finding.described,
        )
    separator = layout.choose_separator(finding.tables)
    write = _RowWriter(separator, layout.line_end)
    origins = find_origins(finding, separator)
    if origins is None:
        rows = (write(_write_values(values)) for values in finding.cursor)
        text, count = _join(rows, finding, layout)
        return Export(write(finding.columns) + text, count, is_table=True, has_names=True)
    text, count = _join(_take_rows(finding, origins, write), finding, layout)
    names = origins.name_columns(finding.columns)
    first = origins.parts[0]
    heading = first.table.heading
    keeps_names = first.is_copy and heading is not None and names == heading.cells
    head = f"{heading.text}{layout.line_end}" if heading and keeps_names else write(names)
    return Export(
        (head if names else "") + text,
        count,
        is_table=True,
        has_names=bool(names),
        is_unsure=origins.is_unsure,
        loses_marks=origins.loses_marks,
    )


def _take_rows(finding: Finding, origins: Origins, write: _RowWriter) -> Iterator[str]:
    """Yield each row of the answer, as it is in the file where that is possible."""
    for values in finding.cursor:
        row = origins.find(values)
        yield f"{row}{write.line_end}" if isinstance(row, str) else write(row)


class _RowWriter:
    """Puts cells into a row of text, with quotes where they are needed."""

    def __init__(self, separator: str, line_end: str) -> None:
        self.line_end = line_end
        self._out = io.StringIO(newline="")
        self._writer = csv.writer(self._out, delimiter=separator, lineterminator=line_end)

    def __call__(self, cells: Sequence[str]) -> str:
        self._out.seek(0)
        self._out.truncate()
        self._writer.writerow(cells)
        return self._out.getvalue()


def _write_values(values: Sequence[object]) -> list[str]:
    return [write_value(value) for value in values]


def _join(rows: Iterable[str], finding: Finding, layout: Layout) -> tuple[str, int]:
    """Return *rows* as one text, and how many there are."""
    out = io.StringIO(newline="")
    count = 0
    for row in rows:
        count += 1
        out.write(row)
        if out.tell() > layout.most_bytes:
            break
    text = out.getvalue()
    if len(text.encode("utf-8", "replace")) > layout.most_bytes:
        raise QueryError(
            "The result is too large for one file. Ask for less. Nothing was saved.",
            finding.described,
        )
    return text, count
