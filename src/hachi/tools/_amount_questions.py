"""Find the amounts for people, such as 1,200.50, that a question takes for numbers.

SQLite reads a text up to the first sign that is no part of a number, so 1,200.50 is 1 for it. It
sorts texts letter by letter, so '950' is above '1 200'. It says nothing about either, and the
answer looks right.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from hachi.tools._file_table import THOUSANDS, is_amount, read_unit
from hachi.tools._select_items import WORD, read_new_names

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence

    from hachi.tools._file_table import Column

    Value = str | bytes | int | float | None

_CONVERT = (
    "Remove the separators first: CAST(REPLACE(..., ',', '') AS REAL) for 1,200.50, or "
    "CAST(REPLACE(REPLACE(..., '.', ''), ',', '.') AS REAL) for 1.200,50."
)
_MISREAD = "SQLite doesn't read the amount {amount!r} as a number. "
_SORTED_WRONG = (
    "{function}(...) compares the texts here letter by letter, so '950' is above '1 200'. "
    "For codes such as phone numbers, use {function}(CAST(... AS TEXT)). For amounts: "
)
_ADDS = frozenset({"sum", "avg", "total", "abs", "round"})
_SORTS = frozenset({"min", "max"})
# What is in the brackets behind these words is used like the brackets.
_PASSES_ON = frozenset({"coalesce", "ifnull", "iif", "then", "else", "distinct", "case"})
_CALCULATES = frozenset("+-*/%")
_COMPARES = frozenset("=<>!") | {"is", "in", "between", "like", "glob", "not"}
_NUMBER_KINDS = re.compile(r"int|real|num|dec|float|double", re.IGNORECASE)
_READ_AS_IT_IS = re.compile(r"[-+]?(?P<number>[0-9]+(?:\.[0-9]+)?)\s*[^-0-9.,'()]*")
_SIDES = frozenset({"CR", "DR"})  # They say whether the amount was paid or received.
_CODE = re.compile(r"\+?0[0-9].*|\+[0-9][0-9\s()]{8,}|[0-9]+(?:\.[0-9]+){3}")
_DECIMALS = re.compile(r"[.,](?![0-9]{3}(?![0-9]))[0-9]+(?=[^0-9]*$)")

Use = Literal["", "number", "sorted"]


@dataclass(frozen=True, slots=True)
class _Place:
    """Where a question uses the value of a column.

    Attributes:
        start: Where the name begins.
        end: Where it ends.
        name: The column, in lower case.
        function: The function around it that sorts, or empty if it calculates.
    """

    start: int
    end: int
    name: str
    function: str


@dataclass(slots=True)
class _Bracket:
    """What the values in a pair of brackets are for.

    Attributes:
        use: Whether they become numbers, are sorted, or neither.
        function: The function that sorts them.
        is_condition: Whether a condition is being read, whose values go nowhere.
    """

    use: Use = ""
    function: str = ""
    is_condition: bool = False


def find_wrong_amounts(db: sqlite3.Connection, sql: str, columns: Sequence[Column]) -> str:
    """Return what to change if *sql* calculates with amounts that SQLite misreads.

    The names in a question don't tell whether a value was made a number before. So the question
    runs once with a look at each value that gets into a calculation.

    Args:
        db: The database with the tables.
        sql: The question.
        columns: The columns of the tables that it reads.

    Raises:
        sqlite3.Error: If that takes too long.
    """
    texts = [column for column in columns if column.amount and column.seems_a_number]
    given = {column.name.lower() for column in columns}
    wanted = {column.name.lower() for column in texts}
    sorted_ones = {column.name.lower() for column in texts if column.has_mostly_amounts}
    for name, meaning in read_new_names(sql).items():
        if name not in given and (not meaning.column or meaning.column in wanted):
            wanted.add(name)
            sorted_ones |= {name} if meaning.column in sorted_ones else set()
    places = [
        place
        for place in _find_places(sql, wanted)
        if not place.function or place.name in sorted_ones
    ]
    return _look_at_values(db, sql, places) if places else ""


def _find_places(sql: str, names: Collection[str]) -> Iterator[_Place]:
    """Yield each place where *sql* calculates with a column, or looks for its largest value."""
    words = [found for found in WORD.finditer(sql) if not found[0].startswith(("--", "/*"))]
    texts = ["", *(found[0].lower() for found in words), ""]
    brackets = [_Bracket()]
    for number, found in enumerate(words, 1):
        word, bracket = texts[number], brackets[-1]
        if word == "(":
            brackets.append(_open_bracket(texts[number - 1 :], bracket))
        elif word == ")" and len(brackets) > 1:
            brackets.pop()
        elif word == "select":
            brackets[-1] = _Bracket()
        elif word in ("case", "when", "then", "else", "end", ","):
            bracket.is_condition = word in ("case", "when")
        elif (name := word.strip('"`[]')) in names and texts[number + 1] not in ("(", "."):
            first = number
            while texts[first - 1] == ".":
                first -= 2
            use = _find_use(texts[first - 1], texts[number + 1], bracket)
            if use:
                function = bracket.function if use == "sorted" else ""
                yield _Place(words[first - 1].start(), found.end(), name, function)


def _makes_a_number(words: Sequence[str]) -> bool:
    """Return whether *words* begin with a function that takes numbers, or with a CAST to one."""
    if words[0] != "cast":
        return words[0] in _ADDS
    depth = 0
    for place, word in enumerate(words):
        depth += (word == "(") - (word == ")")
        if word == "as" and depth == 1:
            return bool(_NUMBER_KINDS.match(words[place + 1]))
    return False


def _open_bracket(words: Sequence[str], around: _Bracket) -> _Bracket:
    """Return what the values in a bracket are for, by the word before it and those behind."""
    word = words[0]
    if _makes_a_number(words):
        return _Bracket("number")
    if word in _SORTS:
        return _Bracket("sorted", word.upper())
    passes_on = word in _PASSES_ON or not (word[:1].isalnum() or word[:1] in '"_`[')
    if passes_on and not around.is_condition:
        return _Bracket(around.use, around.function, is_condition=word == "iif")
    return _Bracket()


def _find_use(before: str, after: str, bracket: _Bracket) -> Use:
    """Return how the value of a column is used, by the words beside it."""
    if before in _CALCULATES or after in _CALCULATES:
        return "number"
    if bracket.is_condition or before in _COMPARES or after in _COMPARES:
        return ""
    return bracket.use


@dataclass(slots=True)
class _Look:
    """Looks at the values that get into the calculations of a question.

    Attributes:
        mistake: What to change, or empty.
        shapes: How the amounts are written that a function sorts, by the number of its place.
        codes: The places where it sorts codes, such as phone numbers.
    """

    mistake: str = ""
    shapes: dict[int, set[str]] = field(default_factory=dict)
    codes: set[int] = field(default_factory=set)

    def at_number(self, value: Value) -> Value:
        """Pass on a value, and end the question if SQLite reads another number in it."""
        if isinstance(value, str) and _is_misread(value.strip()):
            self.mistake = _advise(_MISREAD.format(amount=value.strip()), value.strip())
            raise ValueError  # The rest of the question isn't needed.
        return value

    def at_sorted(self, place: int, value: Value) -> Value:
        """Pass on a value, and note how it is written."""
        if isinstance(value, str) and is_amount(value.strip()):
            if _CODE.fullmatch(value.strip()):
                self.codes.add(place)
            self.shapes.setdefault(place, set()).add(_read_shape(value.strip()))
        return value

    def finish(self, places: Sequence[_Place]) -> str:
        """Return what to change, after the question has read all values."""
        for number, shapes in self.shapes.items():
            if len(shapes) > 1 and number not in self.codes and not self.mistake:
                reason = _SORTED_WRONG.replace("{function}", places[number].function)
                self.mistake = _advise(reason, max(shapes, key=len))
        return self.mistake


def _look_at_values(db: sqlite3.Connection, sql: str, places: Sequence[_Place]) -> str:
    look = _Look()
    db.create_function("look_at_number", 1, look.at_number)
    db.create_function("look_at_sorted", 2, look.at_sorted)
    for number, place in reversed(list(enumerate(places))):
        start = f"look_at_sorted({number}, " if place.function else "look_at_number("
        value = sql[place.start : place.end]
        sql = f"{sql[: place.start]}{start}{value}){sql[place.end :]}"
    try:
        for _row in db.execute(sql):
            pass
    except sqlite3.Error as exc:
        # A question that wasn't looked at to the end can be wrong too. Any other mistake is in
        # the question itself, which tells about it.
        if "interrupted" in str(exc) and not look.mistake:
            raise
    return look.finish(places)


def _advise(reason: str, amount: str) -> str:
    unit = read_unit(amount)
    is_before = unit and amount.lstrip("-+(").startswith(unit)
    also = f" Remove '{unit}' in the same way." if is_before else ""
    return f"{reason}{_CONVERT}{also}"


def _is_misread(cell: str) -> bool:
    """Return whether SQLite reads another number in the text of an amount."""
    if not is_amount(cell):
        return False
    found = _READ_AS_IT_IS.fullmatch(cell)
    return not found or bool(THOUSANDS.fullmatch(found["number"])) or read_unit(cell) in _SIDES


def _read_shape(cell: str) -> str:
    """Return how an amount is written. Texts of one shape sort like their numbers.

    Below zero, that is the other way round, so each of those has a shape of its own.
    """
    return cell if cell[0] in "-(" else re.sub("[0-9]", "0", _DECIMALS.sub("", cell))
