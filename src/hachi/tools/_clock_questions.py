"""Find questions that take ``7.30`` for a number of hours.

A file with ``7.30`` below ``Beginn`` mostly means half past seven. To sort or to compare such
times, their numbers are right. For the hours between two of them, they aren't, and nothing tells
for certain whether ``7.30`` is a time, a price, or 7.3 hours. So the question also runs with 7.5
hours in place of ``7.30``. If the answer is another one, the question has to say which it means.

For the times in a column that gets a colon, that only matters if the question writes a point.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from hachi.tools._amount_conditions import write_pattern
from hachi.tools._column_uses import find_meanings
from hachi.tools._dates_for_sqlite import IS_NO_DAY
from hachi.tools._file_table import show_name
from hachi.tools._parts_of_amounts import HOURS_FIRST, convert_clock, seems_a_clock
from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._second_answer import IS_RANDOM, are_same, copy_table, copy_the_rest
from hachi.tools._select_items import read_new_names, unquote

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterator

    from hachi.tools._amounts import Value
    from hachi.tools._file_table import Column
    from hachi.tools._second_answer import Change
    from hachi.tools._table_questions import Finding

_IS_A_TIME = (
    "{name} seems to have times: {cell!r} is {hours} hours, and not {number}. Use "
    "to_number({name}, 'h:mm') for the hours, also for each other column of times, or "
    "to_number({name}, '.') if they are prices or other numbers."
)
_IS_IN_HOURS = (
    "to_number gives hours for the times in {name}, so {time} is {hours} there. "
    "Write {number}{other}."
)
_CAN_BE_BOTH = (
    "{name} has times, and {time} can be one of them or a number of hours. Write {better} for the "
    "time, or {other} for {time} hours."
)
_IS_A_TIME_OR_HOURS = (
    "{name} has times, and {time} can be {clock} or a number of hours. Use "
    "to_number({name}, 'h:mm') there, and compare it with to_number('{clock}', 'h:mm') for the "
    "time, or with {time} for the hours."
)
_HAS_ITS_FORM = (
    "The times in {name} are written like {cell}, and SQLite compares {time} with them in another "
    "way. Write {better} there, and each other time in the same form."
)
_HAS_BOTH_SIGNS = (
    "Some times in {name} have a point, and others a colon. Use to_number({name}, 'h:mm') there, "
    "and compare it with to_number('{clock}', 'h:mm')."
)
_IS_NO_NUMBER = (
    "{name} has times such as {cell!r}, which SQLite reads neither as a time nor as hours. Use "
    "to_number({name}, 'h:mm'), which is {hours} there."
)
_LIKE, _TEXT, _TEXT_ONLY = "_like_the_cells", "_as_in_the_file", "_as_a_text_in_the_file"
_WITH_COLON = "_with_a_colon"
_NOT_NAMES = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", re.DOTALL)
_KEYWORDS = (
    "all and as between by case distinct else except exists from glob group having in "  # noqa: SIM905
    "intersect is like limit not null offset on or order over select then union when where".split()
)
_NOT_A_VALUE = "|".join(word for word in _KEYWORDS if word != "null")
_ENDS_A_CASE = re.compile(  # Behind a value, it can't be a column with this name.
    rf"((?<!\w)(?!(?:{_NOT_A_VALUE})\s)\w+\s+|['\"`\])]\s*)end(?!\w)", re.IGNORECASE
)
_NAME = (
    rf"(?<![\w.\"`])(?!(?:{'|'.join(_KEYWORDS)})\b)(?:\w+\s*\.\s*)?"
    r"(?:\"[^\"]+\"|`[^`]+`|\[[^\]]+\]|[^\W\d]\w*)(?![\w.]|\s*\()"
)
_NAME_INSIDE = re.compile(
    r"(?:^|[(.])\s*(\"[^\"]+\"|`[^`]+`|\[[^\]]+\]|[^\W\d]\w*)\s*(?=$|[,)]|\sas\s)", re.IGNORECASE
)
_WAYS = r"(?:\s*,\s*'_*')*\s*\)"
_AS_A_NUMBER = r"\s+as\s+(?:real|float|double|numeric|decimal)\s*\)"
_VALUE = (
    rf"(?:\b(?:to_number|min|max)\s*\(\s*{_NAME}{_WAYS}|"
    rf"\bcast\s*\(\s*{_NAME}{_AS_A_NUMBER}|{_NAME})"
)
_TIME = rf"(?:(?<![\w.])[0-9]+(?:\.[0-9]+)?(?![\w.])|'_*'|\bto_number\s*\(\s*'_*'{_WAYS})"
_SIGN = r"(?:<>|[<>=!]=?|\bis\b(?:\s+not\b)?)"
_IN_FRONT = r"(?P<sum>[-+*/|]\s*)?"
_COMPARES = [
    re.compile(_IN_FRONT + pattern, re.IGNORECASE)
    for pattern in (
        rf"(?P<value>{_VALUE})\s*{_SIGN}\s*(?P<time>{_TIME})(?!\s*[-+*/|])",
        rf"(?P<time>{_TIME})\s*{_SIGN}\s*(?P<value>{_VALUE})(?!\s*[-+*/|])",
        rf"(?P<value>{_VALUE})\s*(?:\bnot\s+)?\bbetween\s*(?P<time>{_TIME})\s*and\s*"
        rf"(?P<second>{_TIME})",
        rf"(?P<time>{_TIME})\s*(?:\bnot\s+)?\bbetween\s*(?P<value>{_VALUE})",
    )
]
_IN_A_LIST = re.compile(
    rf"(?P<value>{_VALUE})\s*(?:\bnot\s+)?\bin\s*\((?P<list>[^()]*)\)", re.IGNORECASE
)
_SHOWS_ITS_TEXT = [
    re.compile(pattern.replace("{name}", f"(?P<name>{_NAME})"), re.IGNORECASE)
    for pattern in (
        r"\|\|\s*{name}",
        r"{name}\s*\|\|",
        r"{name}\s*(?:\bnot\s+)?\b(?:like|glob)\b",
        r"\bcast\s*\(\s*{name}\s+as\s+(?:text|varchar|char)",
        r"\b(?:trim|lower|upper|group_concat|string_agg|length|typeof|quote)\s*\(\s*"
        r"(?:distinct\s+)?{name}",
        r"\b(?:printf|format)\s*\([^()]*,\s*{name}\s*(?=[,)])",
    )
]
_TAKES_A_TEXT = re.compile(
    r"\b(?:replace|substr|substring|instr|split_part|ltrim|rtrim|concat|concat_ws)\s*\("
    rf"(?:[^()]*,)?\s*(?P<name>{_NAME})\s*(?=[,)])",
    re.IGNORECASE,
)
_READS_A_DAY = re.compile(
    r"\b(?:(?:date|time|datetime|julianday|unixepoch)\s*\(|strftime\s*\(\s*'_*'\s*,)"
    rf"\s*(?:replace\s*\(\s*)?(?P<name>{_NAME})\s*(?=[,)])",
    re.IGNORECASE,
)
_ONLY_A_NUMBER = re.compile(rf"\bto_number\s*\(\s*({_NAME})\s*\)", re.IGNORECASE)
_MAKES_A_NUMBER = re.compile(  # Of a text such as REPLACE(x, ' Uhr', '').
    r"\b(?:cast|to_number)\s*\(\s*\w+\s*\(|\breplace\s*\([^()]*\)\s*[-+*/]", re.IGNORECASE
)
_QUOTED_NAME = re.compile(r'"[^"]*"')
_HAS_A_POINT = re.compile(r"(?<![0-9.])[0-9]{1,2}\.[0-5][0-9](?![0-9.])")
_ADDS = re.compile(r"[-+]")
_A_CLOCK = re.compile(r"\s*[0-2]?[0-9][:.][0-5][0-9](?::00)?\s*(?:uhr)?\s*", re.IGNORECASE)
_READS_A_TIME = (
    r"\b(?:time\s*\(|strftime\s*\(\s*'_*'\s*,)\s*(?:{name})|"
    rf"\bto_number\s*\(\s*(?:{{name}})\s*,\s*'_{{{len(HOURS_FIRST)}}}'"
)
_FORM = re.compile(r"\s*(?P<hour>[0-9]+)(?:(?P<sign>[.:h])[0-9]+)?(?P<word>.*)", re.IGNORECASE)
_HALF_OF_A_DAY = re.compile(r"(?P<space>\s?)[ap](?P<rest>\.?m\.?)", re.IGNORECASE)
_HOURS_OF_HALF_A_DAY = 12
_A_NUMBER, _A_TEXT, _HOURS, _AS_WRITTEN = 1, 2, 3, 4
_SHIFT = 1e-15  # In a day, that is far below the 12 digits that an answer shows.
_STEP = 2.0**-42


class _Mark(NamedTuple):
    """A time in the copy of a table.

    Attributes:
        column: Where it is from.
        cell: What the table has there, or the number that ``to_number`` gives for it.
        shown: How the time looks in both answers.
        hours: The time.
        kind: What the table has there. As many steps lie between the hours and the number that
            stands for them.
    """

    column: Column
    cell: str | float
    shown: str
    hours: float
    kind: int

    @property
    def is_as_written(self) -> bool:
        """Whether half past seven is 7.30 there, and not 7.5."""
        return self.kind != _HOURS and not (self.column.clocks.has_word or _has_colons(self.column))


def _has_colons(column: Column) -> bool:
    """Return whether all times of a column have a colon in the table."""
    clocks = column.clocks
    return column.gets_colons or (column.is_amount and clocks.can_be and clocks.signs == {":"})


def find_misread_clocks(
    db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if the times of a file count as other numbers.

    Args:
        db: The database with the tables.
        other: An empty one with the same functions. It gets the tables with the hours.
        finding: The question.
        limit: Limits what a question can do in the other one, and for how long.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    clocks = [each for each in _find_clocks(finding) if not _has_colons(each)]
    return _compare(db, other, _Times(clocks, finding), limit)


def find_misread_lengths(
    db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if a question looks for the exact hours between two times.

    In the copy for ``find_misread_clocks``, they are never exactly 8.5. This one also finds a
    point beside the times that have a colon in the table.

    Args:
        db: The database with the tables.
        other: An empty one with the same functions. It gets the tables with the hours.
        finding: The question.
        limit: Limits what a question can do in the other one, and for how long.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    clocks = _find_clocks(finding)
    if not _ADDS.search(_NOT_NAMES.sub("", finding.sql)):
        clocks = [each for each in clocks if _has_colons(each)]
    return _compare(db, other, _Times(clocks, finding, keeps_lengths=True), limit)


def _find_clocks(finding: Finding) -> list[Column]:
    """Return the columns of times that the question can take for numbers."""
    columns = [each for table in finding.used_tables for each in table.columns]
    asked = _find_asked_times(finding, columns)
    has_a_point = bool(_HAS_A_POINT.search(finding.sql))
    return [
        each
        for each in columns
        if each.has_pointed_clocks
        or (has_a_point and _has_colons(each))
        or each.name.lower() in asked
    ]


def _compare(
    db: sqlite3.Connection, other: sqlite3.Connection, times: _Times, limit: Callable[[], object]
) -> str:
    finding = times.finding
    if not times.clocks or IS_RANDOM.search(finding.sql):
        return ""
    for table in finding.tables:
        copy_table(db, other, table, times.find_change)
    copy_the_rest(db, other, finding)
    for count in (1, 2, 3):
        other.create_function("to_number", count, times.to_number)
    other.create_function("unit_of", 1, times.unit_of)
    other.create_function(_TEXT, 1, times.find_cell)
    other.create_function(_TEXT_ONLY, 1, times.find_text)
    other.create_function(_WITH_COLON, 1, times.find_clock)
    other.create_function(_LIKE, 4, times.read_like)
    limit()
    rows = map(times.show, db.execute(finding.sql))
    others = map(times.show, other.execute(_write_question(finding.sql)))
    if are_same(rows, others, is_ordered="order by" in finding.sql.lower()):
        return ""
    return times.advise()


def _find_asked_times(finding: Finding, columns: list[Column]) -> set[str]:
    """Return the columns that must have times, because the question reads them as such."""
    found = set()
    texts = [each for each in read_quoted_texts(finding.sql) if _A_CLOCK.fullmatch(each.text)]
    code = _NOT_NAMES.sub(_leave_out, finding.sql)
    for column in columns:
        if not (column.clocks.can_be and "." in column.clocks.signs):
            continue
        names = [name for name, inside in find_meanings(finding, [column]).items() if inside]
        pattern = _READS_A_TIME.replace("{name}", "|".join(map(write_pattern, names)))
        # Among 7:15 and 8.30, a '9.45' is a time, too. Among 7.15 and 8.30, it can be a number.
        signs = ":." if ":" in column.clocks.signs else ":"
        is_asked = any(each.name in names and set(signs) & set(each.text) for each in texts)
        if is_asked or re.search(pattern, code, re.IGNORECASE):
            found.add(column.name.lower())
    return found


@dataclass(slots=True)
class _Times:
    """The times in some columns, each as a number that no other cell has.

    That number is a little above the hours. So 7.5 hours in a column of times differ from a price
    of 7.5, but no sum shows it. How far it is above them grows with the square of the hours, so
    18.5 hours less 8 are never the number for 10.5, and the order of the times stays.

    But then the length of a shift isn't exactly 8.5 hours. For questions that look for such a
    length, all times can be the same small step above the hours.

    Attributes:
        clocks: The columns.
        finding: The question.
        keeps_lengths: Whether the hours between two times are exact.
        marks: The times by their numbers.
        texts: How the times look in both answers, by their texts in the file.
        examples: A cell of each column, by its name.
        hours: What ``to_number(..., 'h:mm')`` gives for the times, with their columns.
        mistake: What to change in a time that the question compares with them.
        others: The columns without times, and the new names for them.
    """

    clocks: list[Column]
    finding: Finding
    keeps_lengths: bool = False
    marks: dict[float, _Mark] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)
    examples: dict[str, str | float] = field(default_factory=dict)
    hours: dict[Value, Column] = field(default_factory=dict)
    mistake: str = ""
    others: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        """Find the columns without times whose names the question gives to nothing else."""
        columns = [each for table in self.finding.used_tables for each in table.columns]
        times = {clock.name.lower() for clock in self.clocks}
        names = {column.name.lower() for column in columns}
        new_names = read_new_names(self.finding.sql).keys()
        meanings = find_meanings(self.finding, self.clocks)
        self.others = {name for name in new_names if not meanings.get(name)}
        self.others |= names - times - new_names

    def find_change(self, column: Column) -> Change | None:
        """Return how to write the cells of a column, or None if it stays as it is."""
        if not any(column is clock for clock in self.clocks):
            return None

        def _write(cell: Value) -> Value:
            if not isinstance(cell, (str, int, float)):
                return cell
            text = cell if isinstance(cell, str) else f"{cell:.2f}"
            hours = convert_clock(text, HOURS_FIRST)
            if hours is None:
                return cell
            if column.name not in self.examples or text == column.clocks.with_word:
                self.examples[column.name] = cell
            if not isinstance(cell, str):
                return self._mark(_Mark(column, cell, f"{cell:.12g}", hours, _A_NUMBER))
            self.texts[cell] = f"@{hours:.6g}"
            return self._mark(_Mark(column, cell, self.texts[cell], hours, _A_TEXT))

        return "REAL", _write

    def _mark(self, mark: _Mark) -> float:
        if self.keeps_lengths:
            number = mark.hours + mark.kind * _STEP
        else:
            number = mark.hours * (1 + _SHIFT * mark.hours)
            for _ in range(mark.kind):
                number = math.nextafter(number, math.inf)
        self.marks.setdefault(number, mark)
        return number

    def _find_mark(self, value: Value) -> _Mark | None:
        return self.marks.get(value) if isinstance(value, float) else None

    def find_cell(self, value: Value) -> Value:
        """Return the cell that the file has for a time, or any other value as it is."""
        mark = self._find_mark(value)
        return mark.cell if mark else value

    def find_text(self, value: Value) -> Value:
        """Return the text that the file has for a time, or any other value as it is."""
        cell = self.find_cell(value)
        return cell if isinstance(cell, str) else value

    def find_clock(self, value: Value) -> Value:
        """Return a time as SQLite's own functions read it, or any other value as it is."""
        mark = self._find_mark(value)
        minutes = round(mark.hours * 60) if mark else 0
        return f"{minutes // 60:02}:{minutes % 60:02}" if mark else value

    def to_number(self, value: Value, *ways: Value) -> Value:
        """Return what ``to_number`` gives for a cell, and note that this is still a time."""
        mark = self._find_mark(value)
        number = self.finding.amounts.to_number(self.find_cell(value), *ways)
        if mark and (HOURS_FIRST in ways or _has_colons(mark.column)):
            self.hours.setdefault(number, mark.column)
            return number
        if not mark or ways or not isinstance(number, (int, float)):
            return number
        kind = _HOURS if mark.column.clocks.has_word else _AS_WRITTEN
        # Behind to_number, 8.1 for 08.10 looks like a number of hours.
        is_other = not math.isclose(number, mark.hours)
        shown = f"@{mark.hours:.6g}" if is_other else f"{number:.12g}"
        return self._mark(_Mark(mark.column, number, shown, mark.hours, kind))

    def unit_of(self, value: Value) -> Value:
        """Return the unit of a cell."""
        return self.finding.amounts.unit_of(self.find_cell(value))

    def show(self, row: tuple[Value, ...]) -> tuple[str, ...]:
        """Return a row in which the times look the same in both answers."""
        return tuple(map(self._show, row))

    def _show(self, cell: Value) -> str:
        if mark := self._find_mark(cell):
            return mark.shown
        if isinstance(cell, (int, float)):
            return f"{cell:.12g}"
        return self.texts.get(cell, cell) if isinstance(cell, str) else str(cell)

    def read_like(self, value: Value, time: Value, written: str, name: str) -> Value:
        """Return a time of the question in the way in which the value beside it is written.

        Args:
            value: What the question compares it with.
            time: The time.
            written: How the question writes it, or nothing if ``to_number`` has read it.
            name: The column in the value, or empty. A wage can be 12.5, too.
        """
        mark = self._find_mark(value)
        is_other = name.lower() in self.others
        column = mark.column if mark else None if is_other else self.hours.get(value)
        hours = self._read(time, written, column, mark) if column else None
        if hours is None:
            return time
        return self._mark(mark._replace(cell=hours, shown="", hours=hours)) if mark else hours

    def _read(self, time: Value, written: str, column: Column, mark: _Mark | None) -> float | None:
        """Return the hours that the question means, and note what is wrong with its form."""
        number = float(time) if isinstance(time, (int, float)) else None
        clock = convert_clock(written, HOURS_FIRST) if written else None
        if clock is None:
            return number
        like_the_cells = self._write_like_the_cells(column, clock)
        if number is None:
            if mark and written != like_the_cells.strip("'"):
                message = _HAS_BOTH_SIGNS if len(column.clocks.signs) > 1 else _HAS_ITS_FORM
                shown = f"{int(clock)}:{round(clock * 60) % 60:02}"
                parts = {"time": repr(written), "better": like_the_cells, "clock": shown}
                self._note(message, column, **parts)
            elif not mark:
                self._note(_IS_IN_HOURS, column, time=repr(written), **_write_hours(clock))
            return clock
        minutes = written.partition(".")[2]
        if len(minutes) != len("30"):
            return number  # 7.5 are hours.
        if mark and mark.is_as_written:
            can_be_hours = mark.kind == _AS_WRITTEN and not seems_a_clock(written)
            if can_be_hours:
                shown = written.replace(".", ":")
                self._note(_IS_A_TIME_OR_HOURS, column, time=written, clock=shown)
            elif isinstance(mark.cell, str):
                self._note(_HAS_ITS_FORM, column, time=written, better=like_the_cells)
            return number if can_be_hours else clock
        if not seems_a_clock(written) and (not mark or clock == number):
            return number
        self._note_other_hours(written, column, like_the_cells if mark else "")
        return clock

    def _note_other_hours(self, written: str, column: Column, like_the_cells: str) -> None:
        """Note that a number such as 10.09 is another time than ``10:09``.

        Args:
            written: The number.
            column: The times that the question compares it with.
            like_the_cells: The time in their form, or empty if the question has their hours.
        """
        if seems_a_clock(written):
            hours = _write_hours(convert_clock(written, HOURS_FIRST) or 0)
            other = like_the_cells and f", or {like_the_cells} beside the column"
            self._note(_IS_IN_HOURS, column, time=written, other=other, **hours)
        else:
            other = self._write_like_the_cells(column, float(written))
            self._note(_CAN_BE_BOTH, column, time=written, better=like_the_cells, other=other)

    def _note(self, message: str, column: Column, **parts: str) -> None:
        cell = self.examples[column.name]
        shown = repr(cell) if isinstance(cell, str) else f"{cell:.2f}"
        parts = {"other": "", "cell": shown, **parts}
        self.mistake = self.mistake or message.format(name=show_name(column.name), **parts)

    def _write_like_the_cells(self, column: Column, hours: float) -> str:
        """Return a time in the form that a column has, as a question has to write it."""
        hour, minute = divmod(round(hours * 60), 60)
        cell = self.examples[column.name]
        form = _FORM.fullmatch(cell) if isinstance(cell, str) else None
        if not form:
            return f"{hour}.{minute:02}"
        word = form["word"]
        if half := _HALF_OF_A_DAY.fullmatch(word):
            word = f"{half['space']}{'p' if hour >= _HOURS_OF_HALF_A_DAY else 'a'}{half['rest']}"
            hour = hour % _HOURS_OF_HALF_A_DAY or _HOURS_OF_HALF_A_DAY
        shown = f"{hour:02}" if form["hour"].startswith("0") else str(hour)
        return f"'{shown}{form['sign'] or '.'}{minute:02}{word}'"

    def advise(self) -> str:
        """Return what to change if the two answers differ."""
        if self.mistake:
            return self.mistake
        sql = self.finding.sql.lower()
        named = [column for column in self.clocks if column.name.lower() in sql] or self.clocks
        column = next((column for column in named if column.clocks.example), named[0])
        cell = column.clocks.example or str(self.examples.get(column.name, ""))
        hours = convert_clock(cell, HOURS_FIRST)
        if hours is None:
            return ""
        hour, minute = divmod(round(hours * 60), 60)
        message = _IS_A_TIME if column.clocks.example else _IS_NO_NUMBER
        name, number = show_name(column.name), f"{hour}.{minute:02}"
        advice = message.format(name=name, cell=cell, hours=f"{hours:.4g}", number=number)
        code = _NOT_NAMES.sub(_leave_out, self.finding.sql)
        calls = _READS_A_DAY.finditer(_ONLY_A_NUMBER.sub(r"\1", code))
        times = {column.name.lower() for column in self.clocks}
        if call := next((each for each in calls if unquote(each["name"]).lower() in times), None):
            advice += IS_NO_DAY.format(function=call[0].partition("(")[0].strip().lower())
        return advice


def _leave_out(found: re.Match[str]) -> str:
    """Return a text or a comment of the same length, without what is in it."""
    size = len(found[0])
    return f"'{'_' * (size - 2)}'" if found[0][0] == "'" else " " * size


def _write_hours(clock: float) -> dict[str, str]:
    """Return a time as hours, and what a question has to write for exactly these."""
    hours, minutes = f"{clock:.6g}", round(clock * 60)
    exact = f"to_number('{minutes // 60}:{minutes % 60:02}', 'h:mm')"
    is_exact = float(hours) == clock and not seems_a_clock(hours)  # 10:09 is 10.15 hours.
    return {"hours": hours, "number": hours if is_exact else exact}


def _write_question(sql: str) -> str:
    """Return a question with its times in the form that the copy needs."""
    code = _ENDS_A_CASE.sub(r"\1###", _NOT_NAMES.sub(_leave_out, sql))
    changes = dict[tuple[int, int], str]()
    for use in _SHOWS_ITS_TEXT:
        for found in _find_all(use, code):
            changes[found.span("name")] = f"{_TEXT}({sql[slice(*found.span('name'))]})"
    for found in _find_all(_READS_A_DAY, code):
        changes[found.span("name")] = f"{_WITH_COLON}({sql[slice(*found.span('name'))]})"
    if not _MAKES_A_NUMBER.search(code):
        for found in _find_all(_TAKES_A_TEXT, code):
            text = f"{_TEXT_ONLY}({sql[slice(*found.span('name'))]})"
            changes.setdefault(found.span("name"), text)
    for value, (start, end) in _find_times(code):
        time = sql[start:end]
        written = "" if time.lower().startswith("to_number") else time.strip("'")
        column = _NAME_INSIDE.search(sql[slice(*value)])
        name = unquote(column[1]).replace("'", "''") if column else ""
        change = f"{_LIKE}({sql[slice(*value)]}, {time}, '{written}', '{name}')"
        changes.setdefault((start, end), change)
    for (start, end), change in sorted(changes.items(), reverse=True):
        sql = f"{sql[:start]}{change}{sql[end:]}"
    return sql


def _find_all(use: re.Pattern[str], code: str) -> Iterator[re.Match[str]]:
    """Yield each match, but none in a name such as ``"Lead time (days)"``."""
    names = [found.span() for found in _QUOTED_NAME.finditer(code)]
    for found in use.finditer(code):
        if not any(start < found.start() < end for start, end in names):
            yield found


def _find_times(code: str) -> Iterator[tuple[tuple[int, int], tuple[int, int]]]:
    """Yield where a value and a time stand that a question compares, for each such pair."""
    for use in _COMPARES:
        for found in use.finditer(code):
            if not found["sum"]:
                times = [group for group in ("time", "second") if found.groupdict().get(group)]
                yield from ((found.span("value"), found.span(group)) for group in times)
    for found in _IN_A_LIST.finditer(code):
        for time in re.compile(_TIME).finditer(code, *found.span("list")):
            yield found.span("value"), time.span()
