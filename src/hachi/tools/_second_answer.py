"""Answer a question a second time, with numbers in place of the amounts.

A column of amounts is compared by its numbers. SQLite forgets that where a value goes through a
calculation or another SELECT, or is on the right of a comparison, and then it goes letter by
letter. No list of such places is complete. So the question also runs on tables that hold the
numbers themselves. If both answers are the same, SQLite has compared the numbers.

They can also differ for other reasons: rows that tie, words such as TBD, ``RANDOM()``. Such a
question is answered, because a needless refusal leads a model to a worse question.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from functools import partial
from itertools import product, zip_longest
from typing import TYPE_CHECKING

from hachi.tools._amount_conditions import asks_for_words, write_pattern
from hachi.tools._column_uses import find_meanings, find_uses
from hachi.tools._compared_units import find_unlike_units
from hachi.tools._file_table import choose_kind, quote, show_name
from hachi.tools._parts_of_amounts import read_whole
from hachi.tools._quoted_texts import read_quoted_texts

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Collection, Iterable, Iterator, Sequence

    from hachi.tools._amounts import AmountReader, Value
    from hachi.tools._column_uses import Meanings, Uses
    from hachi.tools._file_table import Column, Table
    from hachi.tools._quoted_texts import QuotedText
    from hachi.tools._table_questions import Finding

    Change = tuple[str, Callable[[Value], Value] | None]

_LOST = (
    "SQLite compares amounts letter by letter behind a function, a calculation, or another "
    "SELECT, and that changes the answer here. Use {advice}, instead of the column alone, also in "
    "an inner SELECT."
)
_NO_NAMES = " NATURAL JOIN and USING can't do that, so compare the columns with ON."
_JOINS_BY_NAME = re.compile(r"\b(?:natural|using)\b", re.IGNORECASE)
COMPARES_ALL = re.compile(
    r"\b(?:natural|using|distinct|union|except|intersect)\b|\(\s*select\s+(?:\w+\s*\.\s*)?\*",
    re.IGNORECASE,
)
_ASKS_FOR_A_SIZE = re.compile(r"(?:<|(?<!<)>|[<>]=)\s*$")
IS_RANDOM = re.compile(r"\brandom(?:blob)?\s*\(", re.IGNORECASE)
_NAMES_A_UNIT = re.compile(r"\bunit_of\s*\(|\bto_number\s*\([^()]*,\s*'[^.,']", re.IGNORECASE)
_MOST_COLUMNS_NAMED = 3
_CALL = re.compile(r"\bto_number\s*\([^()]*\)", re.IGNORECASE)
_READ = "read_amount"  # Written as digits, the number for 0:20 wouldn't be exactly the same.


def find_lost_values(
    db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if the numbers in the amounts give another answer than their texts.

    Args:
        db: The database with the tables.
        other: An empty one with the same functions. It gets the tables with the numbers.
        finding: The question.
        limit: Limits what a question can do in the other one, and for how long.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    columns = _find_number_columns(finding)
    if not columns or IS_RANDOM.search(finding.sql):
        return ""
    meanings = find_meanings(finding, columns)
    uses = find_uses(finding.sql, meanings)
    # In a question about sizes, TBD is no number. In others, it is a value like each other one.
    sizes = [column for column in columns if column.name.lower() in uses.by_size]
    keeps_words = not sizes or any(asks_for_words(finding.sql, column.name) for column in columns)
    numbers = [*columns, *_find_texts_with_numbers(finding, uses)] if keeps_words else columns
    kinds = {value.unit.kind for each in find_unlike_units(finding) for value in each.values()}
    read = partial(_find_number, amounts=finding.amounts, kinds=kinds)
    copy = _Copy(numbers, finding.amounts, read, keeps_words=keeps_words)
    for table in finding.tables:
        copy_table(db, other, table, copy.find_change)
    if not keeps_words and len(copy.words) > 1 and _lists_words(finding.sql, columns, meanings):
        return ""
    copy_the_rest(db, other, finding)
    other.create_function(_READ, 1, read)
    if not _compares_sizes(finding):  # Otherwise, the copy needs the size of each amount.
        other.create_function("to_number", 1, copy.to_number)
    other.create_function("to_number", 2, copy.convert)
    limit()
    # Without an order by the amounts, rows that tie can change places, also at the limit.
    whole = finding.sql if uses.is_sorted_by_them else finding.sql[: uses.limit]
    for asked, copy.choose in product(dict.fromkeys((finding.sql, whole)), (min, max)):
        if copy.choose is max and not copy.is_unclear:
            continue
        rows = db.execute(asked)
        others = other.execute(_write_numbers(asked, meanings, finding.amounts))
        shown = map(copy.show, rows), map(copy.show, others)
        if are_same(*shown, is_ordered=uses.is_sorted_by_them):
            return ""
    advice = " and ".join(dict.fromkeys(copy.advise(column) for column in columns))
    return _LOST.format(advice=advice) + (_NO_NAMES if _JOINS_BY_NAME.search(finding.sql) else "")


def copy_table(
    db: sqlite3.Connection,
    other: sqlite3.Connection,
    table: Table,
    find_change: Callable[[Column], Change | None],
) -> None:
    """Copy a table to another database, with other cells in some columns.

    Args:
        db: The database with the table.
        other: Where it goes. If it is there already, the new copy takes its place.
        table: The table.
        find_change: Returns the type of a column in the copy, and what to write for a cell there
            if it isn't the same, or None if the column stays as it is.
    """
    changes = [find_change(column) or (choose_kind(column), None) for column in table.columns]
    kinds = ", ".join(
        f"{quote(column.name)} {kind}"
        for column, (kind, _) in zip(table.columns, changes, strict=True)
    )
    other.execute(f"DROP TABLE IF EXISTS {quote(table.name)}")
    other.execute(f"CREATE TABLE {quote(table.name)} ({kinds})")
    rows = db.execute(f"SELECT * FROM {quote(table.name)}")  # noqa: S608 (quoted)
    places = ", ".join("?" * len(table.columns))
    other.executemany(
        f"INSERT INTO {quote(table.name)} VALUES ({places})",  # noqa: S608 (quoted)
        (
            [write(cell) if write else cell for cell, (_, write) in zip(row, changes, strict=True)]
            for row in rows
        ),
    )


def copy_the_rest(db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding) -> None:
    """Copy the lines of the files, and the other names of the tables."""
    for name in finding.line_tables:
        other.execute(f"CREATE TABLE {quote(name)} (number INTEGER PRIMARY KEY, text TEXT)")
    for name in finding.used_line_tables:
        rows = db.execute(f"SELECT * FROM {quote(name)}")  # noqa: S608 (quoted)
        other.executemany(f"INSERT INTO {quote(name)} VALUES (?, ?)", rows)  # noqa: S608 (quoted)
    for (view,) in db.execute("SELECT sql FROM sqlite_master WHERE type = 'view'").fetchall():
        other.execute(view)


def _find_number_columns(finding: Finding) -> list[Column]:
    """Return the columns of amounts that the question may compare, and whose text it ignores."""
    is_open = bool(COMPARES_ALL.search(finding.sql))
    tables = finding.tables if is_open else finding.used_tables  # NATURAL JOIN isn't noted there.
    amounts = [column for table in tables for column in table.columns]
    amounts = [
        column
        for column in amounts
        if column.is_amount or column.has_words or column.has_unlike_amounts
    ]
    if _NAMES_A_UNIT.search(finding.sql):
        amounts = [
            column
            for column in amounts
            if not (
                column.writing.known_units or column.writing.has_times or column.has_pointed_clocks
            )
        ]
    if "to_number" in finding.sql.lower():  # It gives minutes for 90 min, and hours for 2 h.
        amounts = [
            column
            for column in amounts
            if not any(map(finding.amounts.asks_beside, column.writing.known_units))
        ]
    meanings = find_meanings(finding, amounts)
    uses = find_uses(finding.sql, meanings)
    return [
        column
        for column in amounts
        if (is_open or column.name.lower() in uses.read)
        and column.name.lower() not in uses.as_texts
    ]


def _compares_sizes(finding: Finding) -> bool:
    """Return whether a column with several units, such as h and min, is used without a function."""
    code = _CALL.sub("", finding.sql)
    return any(
        len(column.writing.known_units) > 1
        and re.search(write_pattern(column.name), code, re.IGNORECASE)
        for table in finding.used_tables
        for column in table.columns
    )


def _find_texts_with_numbers(finding: Finding, uses: Uses) -> list[Column]:
    """Return the columns of texts with some numbers, so that a 38 is the same in each column."""
    return [
        column
        for table in finding.tables
        for column in table.columns
        if column.seems_a_number and not column.writing.known_units
        if column.name.lower() not in uses.as_texts
    ]


def _write_numbers(sql: str, meanings: Meanings, amounts: AmountReader) -> str:
    """Return the question with numbers for the texts that it compares with an amount.

    That is 1200 for ``'1,200.00'``, and what is below all numbers for the empty text.
    """
    parts, done = [], 0
    for each in read_quoted_texts(sql):
        number = _find_limit(each, amounts) if meanings.get(each.name) else ""
        if number:
            parts += [sql[done : each.found.start()], number]
            done = each.found.end()
    return "".join([*parts, sql[done:]])


def _find_limit(each: QuotedText, amounts: AmountReader) -> str:
    """Return the number for a text in quotes beside a column of amounts, or an empty text."""
    inside = each.text
    if not inside and _ASKS_FOR_A_SIZE.search(each.found.string, 0, each.found.start()):
        return "-9e999"
    is_number = bool(inside) and not isinstance(_find_number(inside, amounts), str)
    return f"{_READ}({each.found[0]})" if is_number else ""


def _lists_words(sql: str, columns: Sequence[Column], meanings: Meanings) -> bool:
    """Return whether a question lists different words, such as TBD and free, one by one."""
    with_words = {column.name.lower() for column in columns if column.has_words}
    names = [name for name, inside in meanings.items() if not with_words.isdisjoint(inside)]
    listed = "|".join([*map(write_pattern, names), r"(?<![\w.])[0-9]+(?![\w.])"])
    lists = rf"\b(?:group|partition)\s+by\b[^()]*(?:{listed})"
    return bool(names) and bool(COMPARES_ALL.search(sql) or re.search(lists, sql, re.IGNORECASE))


@dataclass(slots=True)
class _Copy:
    """The tables with numbers in some columns.

    Attributes:
        numbers: These columns.
        amounts: What reads the amounts in them.
        read: Gives the number for a cell, or the cell if it has none.
        keeps_words: Whether their words, such as TBD, are in the copy. Otherwise, they are
            missing there.
        words: The words that were found.
        cells: A cell for each number in the copy. The number for ``2 kg`` is in milligrams there
            if another column has grams.
        other_cells: The other cells for the same number, such as ``2000 g``.
        sizes: The numbers from columns with several units, where 2 for ``2 kg`` misleads.
        is_unclear: Whether the question asked for the number of a cell that has two.
        choose: Which of the two it gets, the smaller or the larger one. If the answer is the same
            as in the files with one of them, nothing is lost.
    """

    numbers: Sequence[Column]
    amounts: AmountReader
    read: Callable[[Value], Value]
    keeps_words: bool
    words: set[str] = field(default_factory=set)
    cells: dict[Value, str] = field(default_factory=dict)
    other_cells: dict[Value, set[str]] = field(default_factory=dict)
    sizes: set[Value] = field(default_factory=set)
    is_unclear: bool = False
    choose: Callable[[Iterable[float]], float] = min

    def to_number(self, value: Value) -> Value:
        """Return what ``to_number`` gives for the cell that a number in the copy stands for."""
        if not isinstance(value, (int, float)):
            return self.amounts.to_number(value)
        cells = {self.cells.get(value, ""), *self.other_cells.get(value, ())} - {""}
        found = {self.amounts.find_number(cell) for cell in cells} - {None}
        numbers = [number for number in found if number is not None]
        numbers += [value] if value in self.sizes or not numbers else []
        self.is_unclear = self.is_unclear or len(set(numbers)) > 1
        return self.choose(numbers)

    def convert(self, value: Value, way: Value) -> Value:
        """Return what ``to_number`` gives with a unit, a sign, or the form of a time.

        For a form such as ``'h:mm'``, 9.5 is ten to ten. Here, it can stand for ``9:30``.
        """
        is_a_form = isinstance(way, str) and ":" in way and value not in self.sizes
        cells = (self.cells.get(value, ""), *self.other_cells.get(value, ())) if is_a_form else ()
        return self.amounts.to_number(next((cell for cell in cells if ":" in cell), value), way)

    def find_change(self, column: Column) -> Change | None:
        """Return what to write for the cells of a column, or None if it stays as it is."""
        is_number = any(column is each for each in self.numbers)
        has_units = is_number and len(column.writing.known_units) > 1
        return ("REAL", partial(self._read, has_units=has_units)) if is_number else None

    def _read(self, cell: Value, *, has_units: bool) -> Value:
        number = self.read(cell)
        if isinstance(number, str) and not any(map(str.isdigit, number)):
            self.words.add(number)
            return number if self.keeps_words else None
        if has_units:
            self.sizes.add(number)
        elif isinstance(cell, str) and self.cells.setdefault(number, cell) != cell:
            self.other_cells.setdefault(number, set()).add(cell)
        return number

    def show(self, row: tuple[Value, ...]) -> tuple[str, ...]:
        """Return a row in which ``1,200.00`` and 1200 are written in the same way."""
        missing = () if self.keeps_words else self.words
        cells = (None if cell in missing else self.read(cell) for cell in row)
        return tuple(
            f"{cell:.12g}" if isinstance(cell, (int, float)) else str(cell) for cell in cells
        )

    def advise(self, column: Column) -> str:
        """Return how a question gets the numbers of a column, and keeps its words if it can."""
        if not (self.keeps_words and self.words and column.has_words):
            return column.advise()
        name = show_name(column.name)
        word = min(self.words)
        return f"COALESCE(to_number({name}), {name}), which keeps words such as {word!r}"


def _find_number(cell: Value, amounts: AmountReader, kinds: Collection[str] = ()) -> Value:
    """Return the number in a cell, or the cell if it has none.

    Args:
        cell: The cell.
        amounts: What reads it.
        kinds: What a question compares in several units, such as the mass in ``net < gross`` for
            ``900 g`` and ``1 kg``. Such an amount becomes its size in the smallest unit.
    """
    if not isinstance(cell, str):
        return cell
    unit = amounts.find_unit_of(cell) if kinds else None
    if unit and unit.kind in kinds and (count := amounts.find_number(cell)) is not None:
        return float(f"{count * unit.size:.12g}")
    number = amounts.find_size(cell)
    if number is None and (whole := read_whole(cell.strip())):
        number = whole.number / 60  # Beside 1:02:45, 59:12 is mostly less than an hour.
    return cell if number is None else number


def show_rows(rows: Iterator[tuple[Value, ...]]) -> Iterator[tuple[str, ...]]:
    """Yield each row as texts, with numbers that don't differ in their last digits."""
    for row in rows:
        yield tuple(f"{cell:.12g}" if isinstance(cell, (int, float)) else str(cell) for cell in row)


def are_same(
    rows: Iterator[tuple[str, ...]], others: Iterator[tuple[str, ...]], *, is_ordered: bool
) -> bool:
    """Return whether two answers have the same rows, also in the same order if it matters."""
    left: Counter[tuple[str, ...] | None] = Counter()
    for one, two in zip_longest(rows, others):
        if one != two and is_ordered:
            return False
        if one != two:
            left[one] += 1
            left[two] -= 1
    return not any(left.values())


def changes_the_answer(db: sqlite3.Connection, sql: str, better: str) -> bool:
    """Return whether another way to write a question gives other rows, or another order of them."""
    rows = show_rows(db.execute(sql)), show_rows(db.execute(better))
    return not are_same(*rows, is_ordered="order by" in sql.lower())
