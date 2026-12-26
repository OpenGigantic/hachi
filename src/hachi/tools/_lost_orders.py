"""Find questions that sort or compare versions and dates letter by letter.

A column of versions has an order of its own, in which 3.10 is above 3.9, but ``MAX(version)`` and
``TRIM(version)`` are texts like any other. So is ``strftime('%d.%m.%Y', due)``. No list of the ways
to write that is complete. So the question runs again with a function at each place where an order
matters. It sees what arrives there, and knows the order of versions and dates. Texts such as
``Week 10`` have the same order as versions.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, NamedTuple

from hachi.tools._dates_for_sqlite import find_unread_dates
from hachi.tools._dotted_numbers import split_code
from hachi.tools._file_table import choose_kind, quote, show_name
from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._second_answer import IS_RANDOM, are_same, show_rows
from hachi.tools._select_items import WORD, unquote
from hachi.tools._sorted_places import Place, find_sorted_places, write_orders
from hachi.tools._written_dates import (
    DateForm,
    find_select,
    read_written_dates,
    write_in_order,
)

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterator, Sequence

    from hachi.tools._amounts import Value
    from hachi.tools._file_table import Column
    from hachi.tools._table_questions import Finding
    from hachi.tools._written_dates import WrittenDate

_LOSES_ITS_ORDER = (
    "Behind a function or under another name, SQLite compares {name} letter by letter, so {higher} "
    "is above {lower}, and that changes the answer here. Write COLLATE parts behind it: "
    "{example} COLLATE parts."
)
_IS_OUT_OF_ORDER = (
    "{writer} gives texts, and SQLite sorts and compares them letter by letter, so {earlier!r} "
    "comes after {later!r}. Show them, but sort and compare by {better}, which gives texts such as "
    "{example!r}."
)
_HAS_NO_VALUE = (
    "{function}(...) has no value for {text!r}, because SQLite's own functions only read dates "
    "such as '2026-02-28'. Give it {better}."
)
_BY_PARTS = "TEXT COLLATE parts"
_BESIDE_IT = "sorted_day, after adding {day} AS sorted_day to the SELECT that writes them"
_ANY_DATE = "the date from which the question makes them"
_ORDER, _READ = "seen_order", "seen_"
_NOT_NAMES = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", re.DOTALL)
_IN_QUOTES = re.compile(r"\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]")
_IS_A_TABLE = re.compile(r"\s*\([^()]*\)\s*as\s*(?:not\s+)?(?:materialized\s*)?\(", re.IGNORECASE)
_READS_A_DATE = re.compile(
    r"\b(strftime|date|time|datetime|julianday|unixepoch)(?=\s*\()", re.IGNORECASE
)
_JOINS_TEXTS = re.compile(r"\|\||\b(?:printf|format|concat|concat_ws)\s*\(", re.IGNORECASE)
_SELECTS = re.compile(r"\bselect\b", re.IGNORECASE)
_JOINS_ROWS = re.compile(r"\b(?:union|except|intersect)\b", re.IGNORECASE)
_DAY_FIRST = DateForm.read("%d.%m.%Y", is_guessed=True)
_MONTH_FIRST = DateForm.read("%m/%d/%Y", is_guessed=True)
_AS_IN_SQLITE = DateForm.read("%Y-%m-%d")
_A_CODE = re.compile(r"v?\d+(?:\.\d+)+(?:[-+.]?(?:a|b|rc|alpha|beta|dev|post|pre)[-.]?\d*)?", re.I)
_NUMBERS = re.compile(r"(?<![a-z])[0-9]+")

_Key = tuple[str, object, str]


class _Lost(NamedTuple):
    """Two texts whose order by letters is wrong: the higher one, and the one above which it is."""

    lower: str
    higher: str
    form: DateForm | None


@dataclass(slots=True)
class _Look:
    """Compares the texts that arrive at the places of a question, and notes what is lost there.

    Attributes:
        codes: The cells of the columns of versions.
        given: The texts of the question, and the dates of the file, which no function wrote.
        reads: Runs one of SQLite's own functions.
        forms: The forms that the question gives to dates.
        lost: The first two texts in the wrong order at each place, by its number.
        arrived: The texts at each place.
        unread: A function without a value for a written date, and that date.
    """

    codes: set[str]
    given: set[str]
    reads: Callable[[str, tuple[Value, ...]], Value]
    forms: Sequence[DateForm] = ()
    lost: dict[int, _Lost] = field(default_factory=dict)
    arrived: dict[int, set[str]] = field(default_factory=lambda: defaultdict(set))
    unread: tuple[str, str] | None = None
    keys: dict[str, tuple[_Key, DateForm | None] | None] = field(default_factory=dict)

    def begin(self, forms: Sequence[DateForm]) -> None:
        """Look again, for dates in other forms."""
        self.forms, self.unread = forms, None
        self.lost.clear()
        self.arrived.clear()
        self.keys.clear()

    def compare(self, place: int, first: str, second: str) -> int:
        """Return the order of two texts: by their dates or parts, or else by their letters."""
        self.arrived[place] |= {first, second}
        by_letters = (first > second) - (first < second)
        one, other = self._find_key(first), self._find_key(second)
        if not by_letters or not one or not other or one[0][0] != other[0][0]:
            return by_letters
        order = (one[0] > other[0]) - (one[0] < other[0])
        if order and order != by_letters and place not in self.lost:
            # A date of the file beside one of the question is the matter of another check.
            forms = [form for form in (one[1], other[1]) if form and form.is_out_of_order]
            texts = {first, second} - self.given
            if one[1] is None:  # A dash among versions isn't one, so its place says nothing.
                is_lost = bool(_NUMBERS.search(first) and _NUMBERS.search(second))
            else:
                is_lost = bool(forms) and any(map(forms[0].find_order, texts))
            if is_lost:
                pair = (first, second) if by_letters > 0 else (second, first)
                form = forms[0] if forms else None
                self.lost[place] = _Lost(higher=pair[0], lower=pair[1], form=form)
        return order or by_letters

    def _find_key(self, text: str) -> tuple[_Key, DateForm | None] | None:
        if text not in self.keys:
            self.keys[text] = self._read_key(text)
        return self.keys[text]

    def _read_key(self, text: str) -> tuple[_Key, DateForm | None] | None:
        if text in self.codes:
            return ("code", split_code(text), text), None
        for form in self.forms:
            if day := form.find_order(text):
                return ("date", *day), form
        if self.codes and _A_CODE.fullmatch(text):
            return ("code", split_code(text), text), None
        return None

    def find_mistakes(self) -> dict[int, _Lost]:
        """Return what is lost at each place, except for other texts that look like versions.

        A room or a price can be 1.10, too. Where versions are sorted, each text is a version of the
        file, or a part of one as in ``REPLACE(version, 'v', '')``.
        """
        return {
            place: lost
            for place, lost in self.lost.items()
            if lost.form or _are_in(self.codes, self.arrived[place] - self.given)
        }

    def _is_written(self, text: str) -> bool:
        forms = (form for form in self.forms if form.is_out_of_order)
        return text not in self.given and any(form.find_order(text) for form in forms)

    def read_date(self, function: str, *values: Value) -> Value:
        """Return what a date function gives, and note if it can't read a written date."""
        value = self.reads(function, values)
        place = 1 if function == "strftime" else 0
        text = values[place] if len(values) > place else None
        if value is None and isinstance(text, str) and self._is_written(text):
            self.unread = self.unread or (function, text)
        return value


def _are_in(codes: set[str], texts: set[str]) -> bool:
    """Return whether each text is one of the codes or a part of one, also with a v before it."""
    parts = {""}
    for code in map(str.lower, codes):
        parts.add(code.removeprefix("v"))
        if found := _A_CODE.search(code):
            parts.add(found[0].removeprefix("v"))
            numbers = _NUMBERS.findall(found[0])
            parts.update(".".join(numbers[:count]) for count in range(1, len(numbers) + 1))
    return all(text.lower().removeprefix("v") in parts for text in texts)


def find_lost_orders(
    db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if a question compares versions or its own dates as other texts.

    Args:
        db: The database with the tables.
        other: Another one, which reads the dates.
        finding: The question.
        limit: Limits how long this can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    columns = [column for table in finding.used_tables for column in table.columns]
    codes = [column for column in columns if choose_kind(column) == _BY_PARTS]
    dates = [date for date in read_written_dates(finding.sql) if date.order.is_out_of_order]
    joins = bool(_JOINS_TEXTS.search(_NOT_NAMES.sub("''", finding.sql)))
    days = [column for column in columns if column.is_date] if joins else []
    if not (codes or dates or days) or IS_RANDOM.search(finding.sql):
        return ""

    def _read(function: str, values: tuple[Value, ...]) -> Value:
        sql = f"SELECT {function}({', '.join('?' * len(values))})"  # noqa: S608 (a known function)
        return other.execute(sql, values).fetchone()[0]  # type: ignore[no-any-return]

    given = {each.text for each in read_quoted_texts(finding.sql)}
    given |= _read_cells(db, finding, [column for column in days if column.dates.example])
    look = _Look(_read_cells(db, finding, codes), given, _read)
    places = {
        place: f"{_ORDER}_{number}" for number, place in enumerate(find_sorted_places(finding.sql))
    }
    for number, name in enumerate(places.values()):
        db.create_collation(name, partial(look.compare, number))
    whole = write_orders(finding.sql, places)
    whole = _read_dates_with(look, db, whole) if dates or days else whole
    forms, found = [date.order for date in dates], ""
    for joined in (_DAY_FIRST, _MONTH_FIRST) if days else (None,):
        # In 20.03.2025, there is also a 20.03., so the forms with a year come first.
        all_forms = [*forms, _AS_IN_SQLITE, *([joined] if joined else [])]
        look.begin(sorted(all_forms, key=lambda form: not form.has_a_year))
        limit()
        for _ in db.execute(whole):
            pass
        if joined and not joined.can_be_meant(look.keys):
            continue
        if look.unread and not dates and (named := find_unread_dates(db, other, finding, limit)):
            return named  # It knows the column with the dates.
        # As 03/04/2025 can be two days, a question that puts them together can be wrong in both.
        if not (mistake := _explain(db, finding, look, places)):
            return ""
        found = found or mistake
    return found


def _read_cells(db: sqlite3.Connection, finding: Finding, columns: list[Column]) -> set[str]:
    """Return the different texts in some columns."""
    return {
        cell
        for table in finding.used_tables
        for column in table.columns
        if any(column is each for each in columns)
        for (cell,) in db.execute(f"SELECT {quote(column.name)} FROM {quote(table.name)}")  # noqa: S608 (quoted)
        if isinstance(cell, str)
    }


def _read_dates_with(look: _Look, db: sqlite3.Connection, sql: str) -> str:
    """Return a question that calls *look* in place of SQLite's own functions for dates."""
    calls = [*_find_calls(sql)]
    for function in {call[1].lower() for call in calls}:
        db.create_function(f"{_READ}{function}", -1, partial(look.read_date, function))
    for call in reversed(calls):
        sql = f"{sql[: call.start()]}{_READ}{sql[call.start() :]}"
    return sql


def _find_calls(sql: str) -> Iterator[re.Match[str]]:
    code = _NOT_NAMES.sub(lambda text: "_" * len(text[0]), sql)
    code = _IN_QUOTES.sub(lambda name: "_" * len(name[0]), code)
    calls = _READS_A_DATE.finditer(code)
    return (call for call in calls if not _IS_A_TABLE.match(code, call.end()))


def _find_end(sql: str, start: int) -> int:
    """Return where the brackets of a call end that begins at a place."""
    depth = 0
    for word in WORD.finditer(sql, start):
        depth += (word[0] == "(") - (word[0] == ")")
        if word[0] == ")" and not depth:
            return word.end()
    return len(sql)


def _explain(
    db: sqlite3.Connection, finding: Finding, look: _Look, places: dict[Place, str]
) -> str:
    """Return what to change if what *look* has seen changes the answer."""
    sql = finding.sql
    if look.unread:
        function, text = look.unread
        calls = [
            Place(call.start(), _find_end(sql, call.start()))
            for call in _find_calls(sql)
            if call[1].lower() == function
        ]
        dates = [each for each in _find_dates(sql) if each.order.find_order(text)]
        better, _ = _find_better(finding, dates, calls)
        return _HAS_NO_VALUE.format(function=function, text=text, better=better)

    def _changes(chosen: dict[Place, str]) -> bool:
        # The order behind the argument of MAX would also count outside of its brackets.
        around = {
            place: "BINARY"
            for place in places
            if any(place.start <= each.start and each.end <= place.end for each in chosen)
            and not _SELECTS.search(sql[slice(*place)])
        }
        better = write_orders(sql, around | chosen)
        rows, others = (show_rows(db.execute(each)) for each in (sql, better))
        return not are_same(rows, others, is_ordered="order by" in sql.lower())

    mistakes = {
        number: lost
        for number, lost in look.find_mistakes().items()
        if not lost.form or not _is_in_the_file(db, finding, lost.form, look.arrived[number])
    }
    pairs = {place: mistakes[number] for number, place in enumerate(places) if number in mistakes}
    lost = {place: places[place] for place in pairs}
    if not lost or not _changes(lost):
        return ""
    # A column alone keeps its order, so the mistake is at another place, if there is one.
    columns = [column for table in finding.used_tables for column in table.columns]
    own_names = {column.name.lower() for column in columns}
    ranked = sorted(lost, key=lambda place: unquote(sql[slice(*place)]).lower() in own_names)
    alone = (place for place in ranked if len(lost) == 1 or _changes({place: lost[place]}))
    place = next(alone, ranked[0])
    lower, higher, form = pairs[place]
    if form:
        writer = "The question" if form.is_guessed else f"strftime({form.form!r}, ...)"
        earlier, later = (higher, lower) if form.is_guessed else form.show_examples()
        if form.is_guessed:
            better, example = _find_day(db, finding, form, (lower, higher))
        else:
            dates = [each for each in _find_dates(sql) if each.order == form]
            better, example = _find_better(finding, dates, [place])
        return _IS_OUT_OF_ORDER.format(
            writer=writer, earlier=earlier, later=later, better=better, example=example
        )
    codes = [column for column in columns if choose_kind(column) == _BY_PARTS]
    fits = (each for each in codes if _are_in(_read_cells(db, finding, [each]), {lower, higher}))
    return _LOSES_ITS_ORDER.format(
        name=show_name(next(fits, codes[0]).name),
        higher=repr(higher),
        lower=repr(lower),
        example=sql[slice(*place)],
    )


def _is_in_the_file(
    db: sqlite3.Connection, finding: Finding, form: DateForm, texts: set[str]
) -> bool:
    """Return whether the texts that look like dates are cells of a column that has none."""
    like_dates = {text for text in texts if form.find_order(text)}
    return any(
        like_dates <= _read_cells(db, finding, [column])
        for table in finding.used_tables
        for column in table.columns
        if not column.is_date
    )


def _find_dates(sql: str) -> list[WrittenDate]:
    return [date for date in read_written_dates(sql) if date.order.is_out_of_order]


def _find_better(
    finding: Finding, dates: Sequence[WrittenDate], places: Sequence[Place]
) -> tuple[str, str]:
    """Return what to use in place of a date that the question writes, and what that gives.

    Args:
        finding: The question.
        dates: The dates that can be meant.
        places: Where the question uses one of them.
    """
    sql = finding.sql
    words = {unquote(word[0]).lower() for each in places for word in WORD.finditer(sql, *each)}
    named = [
        date
        for date in dates
        if date.name in words or any(start <= date.found.start() < end for start, end in places)
    ]
    if len({date.value for date in named or dates}) != 1:
        return _ANY_DATE, _AS_IN_SQLITE.show_examples()[1]
    date = (named or dates)[0]
    if any(date.found.start() == place.start for place in places):
        columns = {
            column.name.lower(): column.dates.example
            for table in finding.used_tables
            for column in table.columns
        }
        if columns.get(unquote(date.value).lower()):
            return f"to_date({date.value})", _AS_IN_SQLITE.show_examples()[1]
    better, example = write_in_order(date.value, date.order.sort_parts())
    inside = find_select(sql, date.found.start())
    is_inside = all(find_select(sql, start) == inside for start, _ in places)
    if is_inside and not _JOINS_ROWS.search(sql):
        return better, example
    return _BESIDE_IT.format(day=better), example


def _find_day(
    db: sqlite3.Connection, finding: Finding, form: DateForm, texts: Sequence[str]
) -> tuple[str, str]:
    """Return what gives the dates that a question puts together, and one of them."""
    parts = [found[0] for found in map(form.find_order, texts) if found]
    days = {f"{year}-{int(month):02}-{int(day):02}" for year, month, day in parts}
    example = _AS_IN_SQLITE.show_examples()[1]
    for table in finding.used_tables:
        for column in table.columns:
            if not column.is_date:
                continue
            name = show_name(column.name)
            day = f"to_date({name})" if column.dates.example else f"date({name})"
            query = f"SELECT DISTINCT date({day}) FROM {quote(table.name)}"  # noqa: S608 (quoted)
            if days <= {cell for (cell,) in db.execute(query)}:
                is_inside = len(_SELECTS.findall(finding.sql)) == 1
                return day if is_inside else _BESIDE_IT.format(day=day), example
    return _ANY_DATE, example
