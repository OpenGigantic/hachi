"""Build a new Excel workbook from rows, without a guess at what a text means."""

from __future__ import annotations

import io
import re
import unicodedata
from collections import Counter
from copy import copy
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated

from pydantic import Field, TypeAdapter, ValidationError, WrapValidator
from pydantic_core import PydanticCustomError

from hachi.tools._document_content import (
    DocumentPart,
    UnusableContentError,
    check_rows,
    name_place,
    read_content,
    write_text,
)
from hachi.tools._workbook_formulas import FormulaError, write_formula

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from openpyxl.cell.cell import Cell as SavedCell
    from openpyxl.worksheet.worksheet import Worksheet
    from pydantic import ValidatorFunctionWrapHandler

# What Excel allows.
_MOST_COLUMNS = 16_384
_MOST_CELL_CHARACTERS = 32_767
_MOST_NAME_CHARACTERS = 31
_FORBIDDEN_IN_NAMES = re.compile(r"[\[\]:*?/\\]|^'|'$")
_RESERVED_NAME = "history"
_MOST_DIGITS = 15
_LARGEST_NUMBER = 9.99999999999999e307
# From this length on, Excel shows a whole number as 4.00638E+12 unless it is told not to.
_LONG_NUMBER_DIGITS = 12
# Excel has no day before 1900, and it takes 29 February 1900 for a real one.
_FIRST_DAY = date(1900, 3, 1)

_MOST_CELLS = 200_000  # Far more than a model writes in one call, and built in seconds.
_ISO_DATE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?P<time>[T ](?:[01][0-9]|2[0-3]):[0-9]{2}(?::[0-9]{2})?)?"
)
# What Excel reads anew, as a formula, a number, or a date, when a person edits the cell.
_READ_ANEW = re.compile(r"^[=+\-@]|[0-9]")
_WIDEST_COLUMN = 60
_NARROWEST_COLUMN = 8
_FORMULA_WIDTH = 12  # The result isn't known.
_HEADER_FILL = "FFD9E2EC"
_KINDS = ("number", "date", "text", "true or false value", "formula")


class Formula(DocumentPart):
    """A formula. Only this makes one, so a text from a web page or a CSV file never does."""

    formula: str


def _refuse_other_cells(value: object, check: ValidatorFunctionWrapHandler) -> object:
    try:
        return check(value)
    except ValidationError as exc:
        raise PydanticCustomError(
            "cell",
            'A cell is a text, a number, true, false, "" if it is empty, or {{"formula": '
            '"=SUM(B2:B9)"}}',
        ) from exc


_Cell = Annotated[str | int | float | bool | Formula | None, WrapValidator(_refuse_other_cells)]
# A cell as it is saved: a day is a date then, and a formula is checked.
_Value = str | int | float | bool | date | Formula | None


class Sheet(DocumentPart):
    """A sheet. Its first row is the header."""

    name: str
    rows: list[list[_Cell]] = Field(min_length=1)


_SHEETS: TypeAdapter[list[Sheet]] = TypeAdapter(Annotated[list[Sheet], Field(min_length=1)])


@dataclass(frozen=True, slots=True)
class Workbook:
    """A workbook that isn't saved yet.

    Attributes:
        data: The bytes of the file.
        summary: What is in it.
        has_formulas: Whether some cells get their value only when a program calculates them.
        long_numbers: How many numbers became texts, because Excel would cut their digits.
    """

    data: bytes
    summary: str
    has_formulas: bool
    long_numbers: int


def build_workbook(sheets: object) -> Workbook:
    """Return a workbook with *sheets*, as a model sent them.

    Raises:
        UnusableContentError: If something in them doesn't fit into a workbook.
    """
    import openpyxl

    given = read_content(_SHEETS, sheets, "sheets")
    names = _check_names(given)
    size = sum(len(row) for sheet in given for row in sheet.rows)
    if size > _MOST_CELLS:
        raise UnusableContentError(
            "sheets", f"has {size:,} cells. At most {_MOST_CELLS:,} fit into one workbook."
        )
    tables = {sheet.name: _convert_rows(sheet, names) for sheet in given}
    book = openpyxl.Workbook()
    book.remove(book.active)
    book.properties.creator = None  # The library would name itself.
    for name, rows in tables.items():
        _fill(book.create_sheet(name), rows)
    file = io.BytesIO()
    book.save(file)
    return Workbook(
        data=file.getvalue(),
        summary=", ".join(_describe(name, rows) for name, rows in tables.items()),
        has_formulas=any(isinstance(cell, Formula) for cell in _list_cells(tables.values())),
        long_numbers=sum(map(_is_long_number, _list_cells(sheet.rows for sheet in given))),
    )


def _list_cells(tables: Iterable[Sequence[Sequence[_Value]]]) -> Iterable[_Value]:
    return (cell for rows in tables for row in rows for cell in row)


def _check_names(sheets: Sequence[Sheet]) -> dict[str, str]:
    """Return the name of each sheet by the same name in lower case, or refuse one."""
    names: dict[str, str] = {}
    for at, sheet in enumerate(sheets):
        place, name = name_place("sheets", at), sheet.name
        write_text(name, place)
        if not name.strip():
            raise UnusableContentError(place, "has no name.")
        if _count_characters(name) > _MOST_NAME_CHARACTERS:
            raise UnusableContentError(
                place, f"has a name with more than {_MOST_NAME_CHARACTERS} characters: '{name}'."
            )
        if any(mark in name for mark in "\t\r\n"):
            raise UnusableContentError(place, "has a line break or a tab in its name.")
        if (found := _FORBIDDEN_IN_NAMES.search(name)) is not None:
            raise UnusableContentError(
                place,
                f"has the name '{name}'. Excel allows no {found.group()} there. Of the marks "
                "[ ] : * ? / \\ it allows none, and no ' at the beginning or end.",
            )
        if name.casefold() == _RESERVED_NAME:
            raise UnusableContentError(
                place, f"has the name '{name}', which Excel keeps to itself."
            )
        if name.casefold() in names:
            raise UnusableContentError(
                place, f"has the name '{name}' twice. Upper and lower case count as the same."
            )
        names[name.casefold()] = name
    return names


def _count_characters(text: str) -> int:
    """Return how long Excel finds *text*. Some characters, such as emoji, count as two."""
    return len(text.encode("utf-16-le")) // 2


def _convert_rows(sheet: Sheet, names: Mapping[str, str]) -> list[list[_Value]]:
    place = f"Sheet '{sheet.name}'"
    check_rows(sheet.rows, place, _MOST_COLUMNS)
    return [
        [
            _convert(cell, f"{place}, row {row}, column {column}", names)
            for column, cell in enumerate(cells, 1)
        ]
        for row, cells in enumerate(sheet.rows, 1)
    ]


def _convert(cell: _Value, place: str, names: Mapping[str, str]) -> _Value:
    """Return what is saved for *cell*, which is the same value in the form that Excel keeps.

    Raises:
        UnusableContentError: If Excel can't hold it, or if a formula reaches outside.
    """
    if isinstance(cell, Formula):
        formula = write_text(cell.formula, place)
        try:
            return Formula(formula=write_formula(formula, names))
        except FormulaError as exc:
            raise UnusableContentError(place, str(exc)) from exc
    if _is_long_number(cell):
        return str(cell)
    if isinstance(cell, float) and abs(cell) > _LARGEST_NUMBER:
        raise UnusableContentError(
            place, "is larger than the largest number of Excel. Send it as a text."
        )
    if not isinstance(cell, str):
        return cell
    text = write_text(cell, place)
    if _count_characters(text) > _MOST_CELL_CHARACTERS:
        raise UnusableContentError(
            place,
            f"has more than {_MOST_CELL_CHARACTERS:,} characters, the most that a cell holds.",
        )
    return _read_date(text) or text or None


def _is_long_number(cell: _Value) -> bool:
    """Return whether a whole number has more digits than Excel keeps, as many ids have."""
    if isinstance(cell, bool) or not isinstance(cell, int):
        return False
    return len(str(abs(cell))) > _MOST_DIGITS


def _read_date(text: str) -> date | None:
    """Return the day or the time that an ISO date names, if Excel can show the same one."""
    found = _ISO_DATE.fullmatch(text)
    if found is None:
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:  # Such as 30 February.
        return None
    if moment.date() < _FIRST_DAY:
        return None
    return moment if found["time"] else moment.date()


def _fill(sheet: Worksheet, rows: Sequence[Sequence[_Value]]) -> None:
    from openpyxl.styles import Alignment, PatternFill
    from openpyxl.utils import get_column_letter

    wrapped = Alignment(wrap_text=True, vertical="top")
    beside_wrapped = Alignment(vertical="top")
    widths = [_NARROWEST_COLUMN] * len(rows[0])
    for number, row in enumerate(rows, 1):
        needed = [_measure(value) for value in row]
        is_tall = any(map(_needs_lines, row, needed))
        for column, value in enumerate(row):
            if value is None:
                continue
            widths[column] = max(widths[column], min(needed[column], _WIDEST_COLUMN))
            cell = sheet.cell(number, column + 1)
            _write_value(cell, value)
            if is_tall:
                is_wrapped = _needs_lines(value, needed[column])
                cell.alignment = wrapped if is_wrapped else beside_wrapped
    header, fill = copy(sheet.cell(1, 1).font), PatternFill("solid", fgColor=_HEADER_FILL)
    header.bold = True
    for cell in sheet[1]:
        cell.font, cell.fill = header, fill
    sheet.freeze_panes = "A2"
    for column, width in enumerate(widths, 1):
        # Bold letters and the space at both sides of a cell need some room more.
        sheet.column_dimensions[get_column_letter(column)].width = width * 1.1 + 2


def _write_value(cell: SavedCell, value: _Value) -> None:
    """Put *value* into *cell* with the type that it has here, which the library would guess."""
    if isinstance(value, Formula):
        cell.value = value.formula
        return
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"  # Also for "=1+1" and "#N/A".
        cell.quotePrefix = _READ_ANEW.search(value) is not None
    elif isinstance(value, datetime):
        cell.number_format = "yyyy-mm-dd hh:mm:ss" if value.second else "yyyy-mm-dd hh:mm"
    elif isinstance(value, int) and len(str(abs(value))) >= _LONG_NUMBER_DIGITS:
        cell.number_format = "0"


def _needs_lines(value: _Value, width: int) -> bool:
    return isinstance(value, str) and (width > _WIDEST_COLUMN or "\n" in value)


def _measure(value: _Value) -> int:
    """Return how many characters wide *value* is. Those of East Asia count as two."""
    if isinstance(value, Formula):
        return _FORMULA_WIDTH
    text = "" if value is None else str(value)
    return max(
        len(line) if line.isascii() else len(line) + sum(map(_is_wide, line))
        for line in text.split("\n")
    )


def _is_wide(character: str) -> bool:
    return unicodedata.east_asian_width(character) in "WF"


def _describe(name: str, rows: Sequence[Sequence[_Value]]) -> str:
    """Return what became of the values, so that the model sees a number that it sent as text."""
    kinds = Counter(_name_kind(cell) for row in rows for cell in row if cell is not None)
    parts = [_count(kinds[kind], kind) for kind in _KINDS if kinds[kind]]
    below = _count(len(rows) - 1, "row")
    return f"'{name}' with {below} below its header ({', '.join(parts) or 'no values'})"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _name_kind(value: _Value) -> str:
    if isinstance(value, Formula):
        return "formula"
    if isinstance(value, str):
        return "text"
    if isinstance(value, date):
        return "date"
    return "true or false value" if isinstance(value, bool) else "number"
