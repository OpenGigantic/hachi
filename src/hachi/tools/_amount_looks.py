"""Look at each value that gets into a calculation of a question about amounts.

The names in a question don't tell whether a value was made a number before. So it runs once with
a function around each value that it calculates with or sorts, and that function notes what SQLite
would misread.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hachi.tools._amounts import has_more, is_amount
from hachi.tools._misread_amounts import (
    holds_a_number,
    is_misread,
    minds_the_sign,
    read_like_sqlite,
    read_shape,
    tells_units_apart,
)
from hachi.tools._select_items import TAKES_THE_FIRST
from hachi.tools._units import describe_mix

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from hachi.tools._amounts import AmountReader, Value
    from hachi.tools._units import Unit

_MISREAD = "SQLite doesn't read the amount {amount!r} as a number. Use {advice}."
_SORTED_WRONG = (
    "{function} compares the texts here letter by letter, so '950' is above '1 200'. Use {advice}. "
    "For codes such as phone numbers, use CAST(... AS TEXT) there."
)
_IS_A_WORD = "SQLite counts the text {text!r} as 0. Use {advice}, which leaves it out."
_NOT_CHECKED = "It isn't certain that SQLite reads the amounts here. Use {advice}."
_ONLY_ADDS = re.compile(r"(?!.*(?:\b(?:avg|min|max)\b|/)).*\b(?:sum|total)\b", re.I | re.DOTALL)
ORDER_BY = "ORDER BY"
NO_TEXT = "number"  # The shape of a limit that SQLite doesn't turn into a text.
_WORD = ""  # The shape of a text without a digit.
_CODE = re.compile(r"\+?0[0-9].*|\+[0-9][0-9\s()]{8,}|[0-9]+(?:\.[0-9]+){3}")
_AFTER_THE_NUMBER = re.compile(r"[^0-9)]+$")


@dataclass(frozen=True, slots=True)
class Place:
    """Where a question uses the value of a column.

    Attributes:
        start: Where the name begins.
        end: Where it ends.
        name: The column, in lower case.
        function: What sorts or compares it, such as ``MAX(...)``, or empty if it calculates.
        limits: How the numbers are written that it is compared with.
        is_direct: Whether nothing is done with the value before that.
        stands_for: Where the thing is that the name stands for, if that isn't the column.
        is_text: Whether it is a function that gives a text, and not the column.
        cleaned: The column whose amounts it only writes in another way, or empty.
        is_cut: Whether it takes a part of them, such as the one without the unit.
        is_read: Whether ``to_number`` reads the value, and not SQLite.
    """

    start: int
    end: int
    name: str
    function: str
    limits: frozenset[str] = frozenset()
    is_direct: bool = False
    stands_for: tuple[int, int] | None = None
    is_text: bool = False
    cleaned: str = ""
    is_cut: bool = False
    is_read: bool = False


@dataclass(slots=True)
class Look:
    """Looks at the values that get into the calculations of a question.

    Attributes:
        places: The places in the question.
        advice: How a question gets the numbers of a column.
        has_words: Whether a column has words among its numbers, such as TBD.
        reader: What reads the amounts.
        sql: The question.
        mistake: What to change, or empty.
        shapes: How the amounts are written that a function sorts, by the number of its place.
        codes: The places where it sorts codes, such as phone numbers.
        units: The units that it calculates with, if the column has several, by the place.
    """

    places: Sequence[Place]
    advice: Mapping[str, str]
    has_words: bool
    reader: AmountReader
    sql: str
    mistake: str = ""
    shapes: dict[int, set[str]] = field(default_factory=dict)
    codes: set[int] = field(default_factory=set)
    units: dict[int, set[Unit | None]] = field(default_factory=dict)

    def at_number(self, place: int, value: Value, cell: Value = None) -> Value:
        """Pass on a value, and end the question if SQLite reads another number in it.

        Args:
            place: The number of the place.
            value: The value that SQLite reads.
            cell: The amount in the file that it was made of, if it should be the same.
        """
        if not isinstance(value, str):
            return value
        text, is_read = value.strip(), self.places[place].is_read
        if isinstance(cell, str) and self.places[place].is_cut and not has_more(cell):
            cell = None  # Somebody who takes 6,6 apart doesn't mean 6.6.
        amount = cell.strip() if isinstance(cell, str) else text
        number = self.reader.find_number(amount)
        found = self.reader.find_number(text) if is_read else read_like_sqlite(text)
        is_wrong = self._differs(amount, number, found, is_same=isinstance(cell, str))
        if not is_read and self._is_word(text):
            self.reader.zeros.add(text)
            if not _ONLY_ADDS.match(self.sql):
                self.mistake = _IS_A_WORD.format(text=text, advice=self._advise(self.places[place]))
                raise ValueError
        mix = self._find_mix(text, amount)
        if mix:
            units = self.units.setdefault(place, set())
            units.add(self.reader.find_unit_of(amount))
            if len(units) > 1:  # A question about the ones in € only can add them up.
                self.mistake = describe_mix(*mix)
                raise ValueError
        if is_wrong or (not is_read and is_misread(text)):
            advice = f"to_number({mix[0]})" if mix else self._advise(self.places[place])
            advice = _add_example(advice, amount, number)
            self.mistake = _MISREAD.format(amount=text, advice=advice)
            if not mix:  # If a second unit follows, that is the mistake.
                raise ValueError
        return value

    def _differs(
        self, amount: str, number: float | None, found: float | None, *, is_same: bool
    ) -> bool:
        """Return whether the number *found* in a value isn't the *number* of its amount.

        Args:
            amount: The amount in the file.
            number: Its number, if it has one.
            found: The number that the calculation gets.
            is_same: Whether both should be the same, apart from the sign.
        """
        if number is None or found is None:
            return False
        if number < 0 < found and not minds_the_sign(self.sql, amount):
            return True
        return is_same and abs(number) != abs(found)

    def _is_word(self, text: str) -> bool:
        return self.has_words and bool(text) and not any(map(str.isdigit, text))

    def _find_mix(self, text: str, amount: str) -> tuple[str, list[Unit]] | None:
        """Return the column of an amount if it would be added up with ones in other units.

        Args:
            text: The value.
            amount: The amount in the file, from which the question can have removed the unit.
        """
        mix = self.reader.find_mix(self.reader.find_unit_of(amount)) if is_amount(amount) else None
        has_its_unit = self.reader.find_unit_of(text) is not None
        return mix if mix and (has_its_unit or not tells_units_apart(self.sql, mix[1])) else None

    def at_sorted(self, place: int, value: Value) -> Value:
        """Pass on a value, and note how it is written."""
        if isinstance(value, str) and holds_a_number(value.strip()):
            if _CODE.fullmatch(value.strip()):
                self.codes.add(place)
            self.shapes.setdefault(place, set()).add(read_shape(value.strip()))
        elif isinstance(value, str) and self._is_word(value.strip()):
            self.shapes.setdefault(place, set()).add(_WORD)
        return value

    def finish(self) -> str:
        """Return what to change, after the question has read all values."""
        for number, shapes in self.shapes.items():
            if shapes == {_WORD}:
                continue
            place = self.places[number]
            if place.function == ORDER_BY and not TAKES_THE_FIRST.search(self.sql):
                shapes.discard(_WORD)  # Words are behind the numbers, and all rows are shown.
            is_wrong = len(shapes) > 1 and number not in self.codes
            if place.limits:  # A unit behind the number doesn't change the order.
                is_wrong = {_AFTER_THE_NUMBER.sub("", shape) for shape in shapes} != place.limits
            if is_wrong and not self.mistake:
                advice = self._advise(place)
                self.mistake = _SORTED_WRONG.format(function=place.function, advice=advice)
        return self.mistake

    def explain_failure(self, db: sqlite3.Connection, sql: str) -> str:
        """Return what to change if the look failed and the question itself doesn't."""
        try:
            for _row in db.execute(sql):
                pass
        except sqlite3.Error:
            return ""  # The question tells about its own mistake.
        return _NOT_CHECKED.format(advice=self._advise(self.places[0]))

    def _advise(self, place: Place) -> str:
        return self.advice.get(place.name, f"to_number({place.name or '...'})")


def _add_example(advice: str, amount: str, number: float | None) -> str:
    """Return the *advice* with the *number* of an *amount*, if that is known."""
    if number is None:
        return advice
    call, _, example = advice.partition(", which is ")
    # The first amount of the column can have another sign.
    other = f" and {example}" if example[:1] == "-" and number >= 0 else ""
    return f"{call}, which is {number:.15g} for {amount!r}{other}"


def look_at_values(db: sqlite3.Connection, look: Look) -> str:
    """Return what to change in a question, after it ran with a look at its values.

    Args:
        db: The database with the tables.
        look: What looks at them.

    Raises:
        sqlite3.Error: If that takes too long.
    """
    sql, reader = look.sql, look.reader
    db.create_function("look_at_number", 2, look.at_number)
    db.create_function("look_at_number", 3, look.at_number)
    db.create_function("look_at_sorted", 2, look.at_sorted)
    try:
        for _row in db.execute(_add_looks(sql, look.places)):
            pass
    except sqlite3.Error as exc:
        # A question that wasn't looked at to the end can be wrong too.
        if "interrupted" in str(exc) and not look.mistake:
            raise
        if not look.mistake and not reader.mistake:
            return look.explain_failure(db, sql)
    return look.finish()


def _add_looks(sql: str, places: Sequence[Place], span: tuple[int, int] | None = None) -> str:
    """Return *sql*, or a *span* of it, with a function around the value at each place."""
    first, last = span or (0, len(sql))
    edits: list[tuple[int, int, str]] = []
    for number, place in enumerate(places):
        if not first <= place.start < last:
            continue
        kind = "sorted" if place.function else "number"
        cell = f", {place.cleaned}" if place.cleaned and not place.function else ""
        before, behind = f"look_at_{kind}({number}, ", f"{cell})"
        if place.limits and NO_TEXT not in place.limits:
            before, behind = f"CAST({before}", f"{behind} AS TEXT)"  # So the limit is one too.
        if place.stands_for:
            value = _add_looks(sql, places, place.stands_for)
            edits.append((place.start, place.end, f"{before}{value}{behind}"))
        else:
            edits += [(place.start, place.start, before), (place.end, place.end, behind)]
    parts, done = [], first
    for start, end, text in sorted(edits):
        parts += [sql[done:start], text]
        done = end
    return "".join([*parts, sql[done:last]])
