"""Find the amounts for people, such as 1,200.50, that a question takes for numbers.

SQLite reads a text up to the first sign that is no part of a number, so 1,200.50 is 1 for it. It
sorts texts letter by letter, so '950' is above '1 200'. It says nothing about either, and the
answer looks right.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, replace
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
    "{function} compares the texts here letter by letter, so '950' is above '1 200'. "
    "For codes such as phone numbers, use CAST(... AS TEXT) there. For amounts: "
)
_ORDER_BY = "ORDER BY"
_LIMIT = "The comparison with a number"
_LITERAL = r"'[^']*'|[-+]?[0-9]+(?:\.[0-9]+)?"
_LIMITS = re.compile(
    rf"\s*(?:[<>]=?\s*({_LITERAL})|(?:not\s+)?between\s+({_LITERAL})\s+and\s+({_LITERAL}))"
    r"(?![\w.])(?!\s*[-+*/%|(])",
    re.IGNORECASE,
)
_NO_TEXT = "number"  # The shape of a limit that SQLite doesn't turn into a text.
_ADDS = frozenset({"sum", "avg", "total", "abs", "round"})
_SORTS = frozenset({"min", "max"})
# What is in the brackets behind these words is used like the brackets.
_PASSES_ON = frozenset(
    {"coalesce", "ifnull", "iif", "then", "else", "distinct", "case", "trim", "ltrim", "rtrim"}
)
_NO_FUNCTIONS = frozenset(
    {"select", "by", "where", "and", "or", "on", "having", "when", "between", "not"}
)
_CALCULATES = frozenset("+-*/%")
_NEXT_SELECT = frozenset({"union", "except", "intersect"})
_AFTER_THE_ORDER = frozenset({"limit", "offset", "rows", "range", "groups"})
_COMPARES = frozenset("=<>!") | {"is", "in", "between", "like", "glob", "not"}
_NUMBER_KINDS = re.compile(r"int|real|num|dec|float|double", re.IGNORECASE)
_READ_AS_IT_IS = re.compile(r"[-+]?(?P<number>[0-9]+(?:\.[0-9]+)?)\s*[^-0-9.,'()]*")
_SIDES = frozenset({"CR", "DR"})  # They say whether the amount was paid or received.
_CODE = re.compile(r"\+?0[0-9].*|\+[0-9][0-9\s()]{8,}|[0-9]+(?:\.[0-9]+){3}")
_AFTER_THE_NUMBER = re.compile(r"[^0-9)]+$")
_DECIMALS = re.compile(r"[.,](?![0-9]{3}(?![0-9]))[0-9]+(?=[^0-9]*$)")

Use = Literal["", "number", "sorted"]


@dataclass(frozen=True, slots=True)
class _Place:
    """Where a question uses the value of a column.

    Attributes:
        start: Where the name begins.
        end: Where it ends.
        name: The column, in lower case.
        function: What sorts or compares it, such as ``MAX(...)``, or empty if it calculates.
        limits: How the numbers are written that it is compared with.
    """

    start: int
    end: int
    name: str
    function: str
    limits: frozenset[str] = frozenset()


@dataclass(slots=True)
class _Bracket:
    """What the values in a pair of brackets are for.

    Attributes:
        use: Whether they become numbers, are sorted, or neither.
        function: What sorts them, such as ``MAX(...)`` and ``ORDER BY``.
        is_condition: Whether a condition is being read, whose values go nowhere.
        is_compound: Whether they belong to a UNION. Its order can only name its columns.
    """

    use: Use = ""
    function: str = ""
    is_condition: bool = False
    is_compound: bool = False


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
    calculated = set()
    for name, meaning in read_new_names(sql).items():
        if name not in given and (not meaning.column or meaning.column in wanted):
            wanted.add(name)
            sorted_ones |= {name} if meaning.column in sorted_ones else set()
            calculated |= set() if meaning.column else {name}
    places = [
        place
        for place in _find_places(sql, wanted, calculated)
        if not place.function or place.name in sorted_ones or _NO_TEXT in place.limits
    ]
    return _look_at_values(db, sql, places) if places else ""


def _find_places(sql: str, names: Collection[str], calculated: Collection[str]) -> Iterator[_Place]:
    """Yield each place where *sql* calculates with a column, or goes by its order.

    Args:
        sql: The question.
        names: The columns to look for, also under a new name, in lower case.
        calculated: Those that aren't a column of a file.
    """
    words = [found for found in WORD.finditer(sql) if not found[0].startswith(("--", "/*"))]
    texts = ["", *(found[0].lower() for found in words), ""]
    brackets = [_Bracket()]
    for number, found in enumerate(words, 1):
        word, bracket = texts[number], brackets[-1]
        if word == "(":
            brackets.append(_open_bracket(texts, number, bracket))
        elif word == ")" and len(brackets) > 1:
            brackets.pop()
        elif (name := word.strip('"`[]')) in names and texts[number + 1] not in ("(", "."):
            first = number
            while texts[first - 1] == ".":
                first -= 2
            start, use = (
                words[first - 1].start(),
                _find_use(texts[first - 1], texts[number + 1], bracket),
            )
            if use:
                function = bracket.function if use == "sorted" else ""
                yield _Place(start, found.end(), name, function)
            elif limits := _read_limits(sql, found.end(), is_text=name not in calculated):
                yield _Place(start, found.end(), name, _LIMIT, limits)
        else:
            brackets[-1] = _go_on(word, bracket)


def _go_on(word: str, bracket: _Bracket) -> _Bracket:
    """Return what the values behind *word* are for, in the same bracket."""
    if word in ("case", "when", "then", "else", "end", ","):
        return replace(bracket, is_condition=word in ("case", "when"))
    if word == "select" or (word in _AFTER_THE_ORDER and bracket.function == _ORDER_BY):
        return _Bracket(is_compound=bracket.is_compound)
    if word in _NEXT_SELECT:
        return _Bracket(is_compound=True)
    if word == "order" and not bracket.is_compound:
        return _Bracket("sorted", _ORDER_BY)
    return bracket


def _read_limits(sql: str, start: int, *, is_text: bool) -> frozenset[str]:
    """Return how the numbers are written that the value before *start* is compared with.

    Beside a column with texts, SQLite turns a number into a text. Beside a calculated text it
    doesn't, and then each text is above each number.
    """
    found = _LIMITS.match(sql, start)
    limits = [limit for limit in found.groups() if limit] if found else []
    if not all(is_amount(limit.strip("'")) for limit in limits):
        return frozenset()
    return frozenset(
        _read_shape(limit.strip("'")) if is_text or limit[0] == "'" else _NO_TEXT
        for limit in limits
    )


def _makes_a_number(words: Sequence[str], start: int) -> bool:
    """Return whether the bracket at *start* is that of a function that takes numbers.

    A CAST to a number is one too.
    """
    if words[start - 1] != "cast":
        return words[start - 1] in _ADDS
    as_what = _find_in_bracket(words, start, "as")
    return bool(as_what and _NUMBER_KINDS.match(words[as_what + 1]))


def _find_in_bracket(words: Sequence[str], start: int, wanted: str) -> int:
    """Return the place of a word in the bracket at *start*, but not in those within, or 0."""
    depth = 0
    for place in range(start, len(words)):
        if words[place] == wanted and depth == 1:
            return place
        depth += (words[place] == "(") - (words[place] == ")")
    return 0


def _open_bracket(words: Sequence[str], start: int, around: _Bracket) -> _Bracket:
    """Return what the values in the bracket at *start* are for, by the words around it."""
    word = words[start - 1]
    if _makes_a_number(words, start):
        return _Bracket("number")
    if word in _SORTS:
        return _Bracket("sorted", f"{word.upper()}(...)")
    is_name = word not in _NO_FUNCTIONS and (word[:1].isalnum() or word[:1] in ('"', "_", "`", "["))
    if word not in _PASSES_ON and is_name:
        return _Bracket()
    beside = {words[start - 1 - is_name], *words[_find_in_bracket(words, start, ")") + 1 :][:1]}
    if beside & _CALCULATES:
        return _Bracket("number", is_condition=word == "iif")
    if around.is_condition:
        return _Bracket()
    return _Bracket(around.use, around.function, is_condition=word == "iif")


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
            place = places[number]
            is_wrong = len(shapes) > 1 and number not in self.codes
            if place.limits:  # A unit behind the number doesn't change the order.
                is_wrong = {_AFTER_THE_NUMBER.sub("", shape) for shape in shapes} != place.limits
            if is_wrong and not self.mistake:
                reason = _SORTED_WRONG.replace("{function}", place.function)
                self.mistake = _advise(reason, max(shapes, key=len))
        return self.mistake


def _look_at_values(db: sqlite3.Connection, sql: str, places: Sequence[_Place]) -> str:
    look = _Look()
    db.create_function("look_at_number", 1, look.at_number)
    db.create_function("look_at_sorted", 2, look.at_sorted)
    for number, place in reversed(list(enumerate(places))):
        value = sql[place.start : place.end]
        look_at = (
            f"look_at_sorted({number}, {value})" if place.function else f"look_at_number({value})"
        )
        if place.limits and _NO_TEXT not in place.limits:
            look_at = f"CAST({look_at} AS TEXT)"  # So that the number beside it becomes one too.
        sql = f"{sql[: place.start]}{look_at}{sql[place.end :]}"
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
