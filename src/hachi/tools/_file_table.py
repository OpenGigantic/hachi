"""Read the tables in the text of a file."""

from __future__ import annotations

import csv
import io
import re
from contextlib import suppress
from dataclasses import dataclass, field
from itertools import islice
from typing import TYPE_CHECKING, NamedTuple

from hachi.tools._amount_writing import AmountFinder
from hachi.tools._amounts import DATE, NUMBER, describe_reading, is_amount, is_missing, read_unit
from hachi.tools._dates import DateFinder
from hachi.tools._dotted_numbers import DottedFinder, names_a_version
from hachi.tools._lines_above import (
    ROWS_TO_LOOK_AT,
    count_lines_above,
    find_given_separator,
    show_lines,
)
from hachi.tools._mixed_times import look_at_numbers
from hachi.tools._parts_of_amounts import loses_gaps
from hachi.tools._pointed_clocks import (
    PointedClockFinder,
    find_certain_clocks,
    find_pointed_clocks,
    write_with_colon,
)
from hachi.tools._units import describe_conversion

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from collections.abc import Set as AbstractSet

    from hachi.tools._amounts import Sign

_MOST_COLUMNS = 500
_MOST_CHARS_SHOWN = 30
_ROWS_TO_COMPARE = 20
_CHARS_TO_COMPARE = 65_536
_CELLS_TO_LOOK_AT = 1_000
_MOST_WORDS = 20  # Different ones among amounts, such as TBD, free, and on request.

_SHEET = "# Sheet: "
_SEPARATORS = "\t;|,"  # The first one wins if several fit, because 1,5 can be a number.
THOUSANDS = re.compile(r"-?[1-9][0-9]{0,2}(?:\.[0-9]{3})+")
_MONTH = re.compile(
    r"(?:(?:0?[1-9]|1[0-2])[-./])?(?:19|20)[0-9]{2}|(?:19|20)[0-9]{2}[-/][01]?[0-9]"
)
_UP_TO_A_DATE = re.compile(rf".*?(?:{DATE.pattern})[0-9./:-]*")
_PLAIN_NAME = re.compile(r"[^\W\d]\w*")
# SQLite doesn't take these as a name without quotes.
_SQL_WORDS = frozenset(
    {
        "add",
        "all",
        "alter",
        "and",
        "as",
        "autoincrement",
        "between",
        "case",
        "cast",
        "check",
        "collate",
        "commit",
        "constraint",
        "create",
        "current_date",
        "current_time",
        "current_timestamp",
        "default",
        "deferrable",
        "delete",
        "distinct",
        "drop",
        "else",
        "escape",
        "except",
        "exists",
        "foreign",
        "from",
        "group",
        "having",
        "in",
        "index",
        "insert",
        "intersect",
        "into",
        "is",
        "isnull",
        "join",
        "limit",
        "not",
        "nothing",
        "notnull",
        "null",
        "on",
        "or",
        "order",
        "primary",
        "raise",
        "references",
        "returning",
        "select",
        "set",
        "table",
        "then",
        "to",
        "transaction",
        "union",
        "unique",
        "update",
        "using",
        "values",
        "when",
        "where",
    }
)
_MOSTLY = 0.9
_HALF = 0.5


@dataclass
class Column:
    """What the cells of one column have in common."""

    name: str
    numbers: int = 0
    values: int = 0
    points: int = 0  # How many numbers have a point, and how many of those could be 1.200.
    groups: int = 0
    amount: str = ""  # The first cell that is an amount, but not a number to calculate with.
    amounts: int = 0  # How many of the first cells are amounts or numbers.
    date: str = ""  # The first cell with a date or a time, if it is among the first cells.
    grouped: str = ""
    is_code: bool = False  # Whether 3.1 and 3.10 are different here.
    is_named_version: bool = False
    writing: AmountFinder = field(default_factory=AmountFinder)
    decimal: Sign | None = None  # The sign before the decimals, if the amounts tell.
    gaps: set[str] = field(default_factory=set)  # The texts in its cells without a value.
    words: int = 0  # How many cells have no digit, such as TBD.
    different_words: set[str] = field(default_factory=set)
    odd: int = 0  # How many have digits, but are no amount, such as 12a and 180 bol.
    dates: DateFinder = field(default_factory=DateFinder)
    dotted: DottedFinder = field(default_factory=DottedFinder)
    clocks: PointedClockFinder = field(default_factory=PointedClockFinder)
    has_pointed_clocks: bool = False  # Whether 7.30 seems to be half past seven.
    gets_colons: bool = False  # Whether 07.30 is certainly that, and is 07:30 in the table.

    def add(self, cell: str) -> None:
        """Count a cell, which has no spaces around it."""
        if is_missing(cell):
            self.gaps.add(cell.lower())
            return
        self.values += 1
        self.dotted.add(cell)
        self.clocks.add(cell)
        if NUMBER.fullmatch(cell):
            self.numbers += 1
            if "." in cell:
                self.points += 1
                self.groups += THOUSANDS.fullmatch(cell) is not None
                self.grouped = self.grouped or cell
            return
        if self.values <= _CELLS_TO_LOOK_AT or not self.dates.is_empty:
            self.dates.add(cell)
        if self.values <= _CELLS_TO_LOOK_AT or not self.has_mixed_cells:
            is_word = not any(map(str.isdigit, cell))
            self.words += is_word
            if is_word and len(self.different_words) < _MOST_WORDS:
                self.different_words.add(cell)
            self.odd += not is_word and not is_amount(cell)
        if self.values <= _CELLS_TO_LOOK_AT:
            self._look_at(cell)
        else:
            if not self.amount and is_amount(cell):
                self.amount = cell
            if not self.writing.others:  # Otherwise, it isn't a column of amounts.
                self.writing.add(cell)

    def _look_at(self, cell: str) -> None:
        self.writing.add(cell)
        if is_amount(cell):
            self.amounts += 1
            self.amount = self.amount or cell
        if not self.date and DATE.search(cell):
            self.date = cell

    @property
    def has_mixed_cells(self) -> bool:
        """Whether many of them have digits, but are no amount, such as 12a."""
        return self.odd > self.values * (1 - _MOSTLY) or self.writing.is_named_only

    @property
    def is_number(self) -> bool:
        return 0 < self.numbers == self.values and not self.is_code

    @property
    def is_date(self) -> bool:
        """Whether at least half of its values are dates, and it is clear how they are written."""
        return self.dates.are_dates(self.values, is_named_version=self.is_named_version)

    @property
    def has_words_among_dates(self) -> bool:
        """Whether it is a column of dates in which some cells have a word, such as ``n/a``."""
        return self.is_date and (self.dates.has_words or any(self.gaps))

    @property
    def seems_a_number(self) -> bool:
        """Whether it counts as text, although some of its values are numbers or amounts."""
        return bool(self.numbers or self.amount) and not self.is_number and not self.is_code

    @property
    def is_amount(self) -> bool:
        """Whether it holds nothing but numbers and amounts, and it is clear what they are."""
        is_clear = self.decimal is not None or not self.writing.is_unclear
        return self.seems_a_number and bool(self.amount) and self.writing.is_readable() and is_clear

    @property
    def has_mostly_amounts(self) -> bool:
        """Whether it holds amounts for people, and not texts of which some look like one."""
        first = min(self.values, _CELLS_TO_LOOK_AT)
        # Two units that can be converted are no accident, so 3 stone beside them is a weight too.
        are_measured = len(self.writing.known_units) > 1 and not self.writing.mixes_measures
        least = first * (_HALF if are_measured else _MOSTLY)
        is_most = bool(self.amount) and self.amounts + self.numbers >= least
        return is_most or self.has_words

    @property
    def has_unlike_amounts(self) -> bool:
        """Whether it goes by letters although each value is an amount: ``64,5%`` and ``92.5%``."""
        writing = self.writing
        if self.seems_a_number and writing.own_words:
            return True
        is_clear = bool(writing.only_point and writing.only_comma) or writing.has_unclear_times
        return self.seems_a_number and is_clear and not writing.others and not writing.has_codes

    @property
    def mixes_measures(self) -> bool:
        """Whether all its values have a unit, and these can't be converted: ``5 kg`` and ``2 l``.

        It is a text for the order and for comparisons, but its numbers can't be added up.
        """
        return self.writing.mixes_measures and not self.writing.others

    @property
    def has_words(self) -> bool:
        """Whether it holds numbers or amounts, and fewer words, such as TBD in most cells.

        A few cells like ``180 bol.`` count as words, too.
        """
        others = self.words + self.odd
        amounts = self.values - others
        has_few = others <= amounts or len(self.different_words) < min(amounts, _MOST_WORDS)
        return self.seems_a_number and not self.has_mixed_cells and others > 0 and has_few

    @property
    def signs(self) -> set[Sign]:
        """The signs that are certainly before decimals in it."""
        found: set[Sign] = {"."} if self.points > self.groups or self.writing.only_point else set()
        return found | {","} if self.writing.only_comma else found

    def finish(self, name: str, separator: str, signs: AbstractSet[Sign]) -> None:
        """Name the column, and look again at what seems to be a number.

        A file with semicolons comes from a country that writes 1,5 and 1.200.

        Args:
            name: Its name.
            separator: What is between two cells.
            signs: The signs that are certainly before decimals in the file.
        """
        self.name = name
        self.is_named_version = names_a_version(name)
        self.is_code = not self.is_date and self.dotted.are_codes(
            name, is_version=self.is_named_version, has_points=self.points > 0
        )
        usual: Sign = "," if separator == ";" or signs == {","} else "."
        if usual == "," and 0 < self.points == self.groups and signs != {"."}:
            self.amount, self.amounts, self.numbers = self.grouped, self.numbers, 0
        self.writing.only_point += self.points - self.groups
        self.writing.with_point += self.groups
        self.writing.example = self.writing.example or self.grouped
        is_known = signs == {usual} or not (signs or self._can_have_three_decimals(usual))
        self.decimal = self.writing.find_decimal(usual if is_known else None)
        if self.numbers:
            self.writing.units[None] += self.numbers
        if self.writing.mixes_measures or self.writing.is_named_only:
            self.amount, self.amounts = "", 0
        elif self.writing.own_words:
            self.amount = self.writing.odd_one

    def _can_have_three_decimals(self, usual: Sign) -> bool:
        """Return whether each cell is like 52.520, which can be a latitude or a weight."""
        is_money = any(unit.is_money for unit in self.writing.known_units)
        return usual == "," and not is_money and self.writing.with_point == self.values

    def describe(self) -> str:
        name = show_name(self.name)
        if self.is_date and self.dates.example:
            use = self.dates.advise(name)
            return f"{name} (dates; to sort, compare, or calculate use {use})"
        if self.is_number or (self.is_code and self.dotted.example):
            codes = f"codes such as {self.dotted.example!r}, sorted by their parts"
            number = self.clocks.describe(name) if self.has_pointed_clocks else "number"
            return f"{name} ({number if self.is_number else codes})"
        if self.is_amount:
            return f"{name} (amounts, sorted by their value; to calculate use {self.advise()})"
        if self.numbers and not self.is_code:
            use = f"; to calculate use {self.advise()}" if self.amount else ""
            return f"{name} (text, because only {self.numbers} of {self.values} are numbers{use})"
        if self.amount:
            return f"{name} (text; to calculate use {self.advise()})"
        return name if self.is_date else name + self.dotted.numbered.describe()

    def advise(self) -> str:
        """Return how a question gets the numbers in the amounts of this column."""
        if self.has_pointed_clocks:
            return self.clocks.advise(show_name(self.name))
        if self.writing.has_unclear_times:
            return self.writing.describe_times(show_name(self.name))
        if len(units := self.writing.known_units) > 1:
            use = describe_conversion(show_name(self.name), units)
            others = f"all but texts such as {self.writing.other[:_MOST_CHARS_SHOWN]!r}"
            return use.replace("all of them", others) if self.writing.others else use
        if not self.amount:
            return f"to_number({show_name(self.name)})"
        is_unclear = self.writing.is_unclear and self.decimal is None
        example = self.writing.example if is_unclear else self.writing.below_zero or self.amount
        return describe_reading(show_name(self.name), example, self.decimal, is_unclear=is_unclear)


def choose_kind(column: Column) -> str:
    """Return what SQLite is told about a column when its table is made."""
    if column.is_number:
        return "NUMERIC"
    if column.is_code or (column.dotted.numbered.is_numbered and not column.is_date):
        return "TEXT COLLATE parts"
    return "TEXT COLLATE amount" if column.is_amount else "TEXT"


class Row(NamedTuple):
    """A row as it is in the file."""

    text: str  # Without its line end.
    cells: list[str]


@dataclass
class Table:
    """A table in the text. Its rows are read again each time, and not kept."""

    name: str
    read_rows: Callable[[], Iterator[Row]]
    title: str = ""
    separator: str = ""  # What is between two cells in the file, or empty for a workbook.
    above: list[str] = field(default_factory=list)  # The lines above the names, such as a title.
    heading: Row | None = None  # The first row, if it holds the names of the columns.
    columns: list[Column] = field(default_factory=list)
    count: int = 0

    def rows(self) -> Iterator[Row]:
        """Yield the rows below the names. Each has as many cells as the table is wide."""
        rows = self.filled_rows()
        if self.heading:
            next(rows, None)
        for text, cells in rows:
            yield Row(text, cells + [""] * (len(self.columns) - len(cells)))

    def filled_rows(self) -> Iterator[Row]:
        """Yield the rows that aren't empty, from the names of the columns on."""
        filled = (row for row in self.read_rows() if any(cell.strip() for cell in row.cells))
        return islice(filled, len(self.above), None)

    def describe(self) -> str:
        title = f" (sheet {self.title!r})" if self.title else ""
        columns = ", ".join(column.describe() for column in self.columns)
        rows = "row" if self.count == 1 else "rows"
        above = f" below {show_lines(self.above)}" if self.above else ""
        return f"{show_name(self.name)}{title} has {self.count} {rows}{above}: {columns}"


def find_tables(text: str, kind: str, name: str) -> list[Table]:
    """Return the tables in a text that have rows.

    Args:
        text: The text of a file.
        kind: ``"csv"``, ``"tsv"``, ``"sheets"`` for the text of a workbook, or ``""`` for other
            text.
        name: The name for the first table. The next one is called ``name_2``, and so on.
    """
    return [table for table in _find_tables(text, kind, name) if _measure(table)]


def _find_tables(text: str, kind: str, name: str) -> Iterator[Table]:
    if kind in ("csv", "tsv"):
        head = text[:_CHARS_TO_COMPARE].lstrip("\r\n")
        separator = "\t" if kind == "tsv" and "\t" in head else _find_separator(head)
        yield Table(name, lambda: _read_records(text, separator), separator=separator)
    if kind == "sheets":
        for number, sheet in enumerate(text.removeprefix(_SHEET).split(f"\n{_SHEET}"), 1):
            title, _, cells = sheet.partition("\n")
            rows = [Row(line, line.split("\t")) for line in cells.split("\n")]
            sheet_name = name if number == 1 else f"{name}_{number}"
            yield Table(sheet_name, lambda rows=rows: iter(rows), title)  # type: ignore[misc]


def _find_separator(head: str) -> str:
    """Return the separator that divides the first rows of a text into equally many cells.

    If several do so in every row, the first one of ``_SEPARATORS`` is right, because a comma can
    be in every number. Otherwise, it's the one that fits most rows. Lines above the names don't
    count.
    """
    if given := find_given_separator(head):
        return given
    best, best_fit = ",", (0, False, 0)
    for separator in _SEPARATORS:
        before = set(_SEPARATORS[: _SEPARATORS.index(separator)])
        rows: list[list[str]] = []
        with suppress(csv.Error):
            reader = csv.reader(io.StringIO(head, newline=""), delimiter=separator)
            rows = list(islice(reader, _ROWS_TO_COMPARE))
        filled = [cells for cells in rows if any(map(str.strip, cells))]
        widths = [len(cells) for cells in rows if cells]
        above = count_lines_above(rows, _looks_like_a_value)
        if above and any(map(before.intersection, filled[above])):
            above = 0  # The comma of 4,50 divides Coffee;4 from 50;organic.
        width = len(filled[above]) if filled else 0
        if width <= 1:
            continue
        fit = (widths.count(width), above > 0, width)
        if fit[0] == len(widths):
            return separator
        if fit > best_fit:
            best, best_fit = separator, fit
    return best


def _read_records(text: str, separator: str) -> Iterator[Row]:
    """Yield each row with its own text, which has several lines if a cell has a line break."""
    taken: list[str] = []

    def _take() -> Iterator[str]:
        for line in io.StringIO(text, newline=""):
            taken.append(line)
            yield line

    for cells in csv.reader(_take(), delimiter=separator):
        yield Row("".join(taken).rstrip("\r\n"), cells)
        taken.clear()


def read_lines(text: str, table: Table | None) -> Iterator[str]:
    if table and table.separator:
        return (row.text for row in table.read_rows())
    return (line.rstrip("\n") for line in io.StringIO(text, newline=None))


def _measure(table: Table) -> bool:
    """Read the names and kinds of the columns, or return False if it isn't a table."""
    try:
        table.above = _find_lines_above(table)
        rows = table.filled_rows()
        first = next(rows, None)
        if first is None:
            return False
        head = [cell.strip() for cell in first.cells]
        table.columns = [Column("") for _ in head]
        for row in rows:
            _count_row(table, row.cells)
            if len(table.columns) > _MOST_COLUMNS:
                return False
    except csv.Error:
        return False
    if _holds_names(head, table):
        table.heading = first
    else:
        _count_row(table, head)
    names = _name_columns(head if table.heading else [], len(table.columns))
    for place in find_certain_clocks(names, [column.clocks for column in table.columns]):
        column = table.columns[place] = Column("", gets_colons=True)
        for row in table.rows():
            column.add(write_with_colon(row.cells[place].strip()))
        column.writing.open_clock = ""  # Beside 7:30 Uhr, 15:15 begins with hours, too.
    look_at_numbers(table)
    for place in find_pointed_clocks(names, [column.clocks for column in table.columns]):
        table.columns[place].has_pointed_clocks = True
    signs = {sign for column in table.columns for sign in column.signs}
    for column, name in zip(table.columns, names, strict=True):
        column.finish(name, table.separator, signs)
    return len(table.columns) <= _MOST_COLUMNS


def _find_lines_above(table: Table) -> list[str]:
    head = list(islice(table.read_rows(), ROWS_TO_LOOK_AT))
    count = count_lines_above([row.cells for row in head], _looks_like_a_value)
    filled = (row.text for row in head if any(cell.strip() for cell in row.cells))
    return list(islice(filled, count))


def _count_row(table: Table, cells: Sequence[str]) -> None:
    table.count += 1
    table.columns += [Column("") for _ in range(len(cells) - len(table.columns))]
    for column, cell in zip(table.columns, cells, strict=False):
        column.add(cell.strip())


def _holds_names(cells: Sequence[str], table: Table) -> bool:
    """Return whether the first row names the columns, by what is below it."""
    if not table.count:
        return not any(_looks_like_a_value(cell) for cell in cells)
    pairs = zip(cells, table.columns, strict=False)
    return not any(_is_value(cell, column) for cell, column in pairs)


def _looks_like_a_value(cell: str) -> bool:
    is_number = NUMBER.fullmatch(cell) or is_amount(cell) or DATE.search(cell)
    return bool(is_number) and not _MONTH.fullmatch(cell)


def _is_value(cell: str, column: Column) -> bool:
    """Return whether a cell in the first row is a value like those of the *column* below it.

    A number is one, except a year or a month. ``65+``, ``7%``, and a date can be names, so they
    are only values above others that are written like them.
    """
    if is_missing(cell) or _MONTH.fullmatch(cell):
        return False
    if DATE.search(cell):
        return _show_date_form(cell) == _show_date_form(column.date)
    if NUMBER.fullmatch(cell):
        return True
    if not is_amount(cell):
        return False
    unit = read_unit(cell)
    return not unit or unit == read_unit(column.amount)


def _show_date_form(cell: str) -> str:
    """Return how a cell is written up to its date, such as ``a 0.0.0`` for ``Mon 02.01.2026``."""
    found = _UP_TO_A_DATE.match(cell)
    return re.sub(r"[0-9]+", "0", re.sub(r"[^\W\d]+", "a", found[0])) if found else ""


def _name_columns(cells: Sequence[str], width: int) -> list[str]:
    """Return a name for each column, all different. SQLite ignores upper and lower case."""
    names: list[str] = []
    taken: set[str] = set()
    for number in range(1, width + 1):
        given = " ".join(cells[number - 1].split()) if number <= len(cells) else ""
        name = base = given or f"column_{number}"
        suffix = 2
        while name.lower() in taken:
            name = f"{base}_{suffix}"
            suffix += 1
        taken.add(name.lower())
        names.append(name)
    return names


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def show_name(name: str) -> str:
    """Return the name of a table or a column as a question has to write it."""
    is_plain = _PLAIN_NAME.fullmatch(name) and name.lower() not in _SQL_WORDS
    return name if is_plain else quote(name)


def read_cells(table: Table) -> Iterator[list[str | None]]:
    """Yield the cells of each row without spaces around them, and None for a missing value."""
    have_gaps = [loses_gaps(column) for column in table.columns]
    clocks = [place for place, column in enumerate(table.columns) if column.gets_colons]
    for _, row in table.rows():
        cells = [cell.strip() for cell in row]
        for place in clocks:
            cells[place] = write_with_colon(cells[place])
        yield [
            None if not cell or (has_gaps and is_missing(cell)) else cell
            for cell, has_gaps in zip(cells, have_gaps, strict=True)
        ]


def write_value(value: object) -> str:
    """Return a value as text, without the noise at the end of a calculated number."""
    if value is None:
        return ""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else f"{value:.15g}"
    return str(value)
