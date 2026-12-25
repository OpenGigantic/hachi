"""Find the amounts for people, such as 1,200.50, that a question takes for numbers.

SQLite reads a text up to the first sign that is no part of a number, so 1,200.50 is 1 for it. It
says nothing about that, and the answer looks right.

A column of amounts sorts and compares by its numbers. That is lost where a function gets its
values, such as ``COALESCE``, and there SQLite goes letter by letter, so '950' is above '1 200'.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import TYPE_CHECKING, Literal

from hachi.tools._amounts import describe_mix, find_unit_of, is_amount
from hachi.tools._misread_amounts import (
    holds_a_number,
    is_misread,
    minds_the_sign,
    read_like_sqlite,
    read_shape,
    tells_units_apart,
)
from hachi.tools._select_items import WORD, find_ordered_items, read_new_names

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping, Sequence

    from hachi.tools._amounts import AmountReader, Value
    from hachi.tools._file_table import Column
    from hachi.tools._units import Unit

_MISREAD = "SQLite doesn't read the amount {amount!r} as a number. Use {advice}."
_SORTED_WRONG = (
    "{function} compares the texts here letter by letter, so '950' is above '1 200'. Use {advice}. "
    "For codes such as phone numbers, use CAST(... AS TEXT) there."
)
_NOT_CHECKED = "It isn't certain that SQLite reads the amounts here. Use {advice}."
_ORDER_BY = "ORDER BY"
_LIMIT = "The comparison with a number"
_LITERAL = r"'[^']*'|[-+]?[0-9]+(?:\.[0-9]+)?"
_LIMITS = re.compile(
    rf"\s*(?:[<>]=?\s*({_LITERAL})|(?:not\s+)?between\s+({_LITERAL})\s+and\s+({_LITERAL}))"
    r"(?![\w.])(?!\s*[-+*/%|(])",
    re.IGNORECASE,
)
_EQUALS = re.compile(
    rf"\s*(?:==?|<>|!=|(?:not\s+)?in\s*\()\s*({_LITERAL})(?![\w.])(?!\s*[-+*/%|(])", re.IGNORECASE
)
_FORMATS_A_NUMBER = re.compile(r"%[-+ 0-9.,!]*[dfegi]", re.IGNORECASE)
_NO_TEXT = "number"  # The shape of a limit that SQLite doesn't turn into a text.
_ADDS = frozenset({"sum", "avg", "total", "abs", "round"})
_SORTS = frozenset({"min", "max"})
# What is in the brackets behind these words is used like the brackets.
_PASSES_ON = frozenset({"coalesce", "ifnull", "nullif", "iif", "then", "else", "distinct", "case"})
_CLEANS = frozenset({"replace", "trim", "ltrim", "rtrim"})
# They give a text of their own, so what they give is looked at, and not the column.
_MAKES_A_TEXT = _CLEANS | {"substr", "substring", "split_part", "printf", "format"}
_NO_FUNCTIONS = frozenset(
    {"select", "by", "where", "and", "or", "on", "having", "when", "between", "not"}
)
_CALCULATES = frozenset("+-*/%")
_NEXT_SELECT = frozenset({"union", "except", "intersect"})
_AFTER_THE_ORDER = frozenset({"limit", "offset", "rows", "range", "groups"})
_COMPARES = frozenset("=<>!") | {"is", "in", "between", "like", "glob", "not"}
_NUMBER_KINDS = re.compile(r"int|real|num|dec|float|double", re.IGNORECASE)
_CODE = re.compile(r"\+?0[0-9].*|\+[0-9][0-9\s()]{8,}|[0-9]+(?:\.[0-9]+){3}")
_AFTER_THE_NUMBER = re.compile(r"[^0-9)]+$")
_BEFORE_A_COMPARED_VALUE = frozenset("=<>!(") | {"is", "in", "between", "not"}
_BEFORE_A_COLUMN = frozenset({"select", "distinct"})
_BEHIND_A_TERM = frozenset({"", ")", ",", ";", "asc", "desc", "nulls"}) | _AFTER_THE_ORDER

Use = Literal["", "number", "sorted", "compared"]


@dataclass(frozen=True, slots=True)
class _Place:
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


@dataclass(slots=True)
class _Bracket:
    """What the values in a pair of brackets are for.

    Attributes:
        use: Whether they become numbers, are sorted, are compared with a number, or neither.
        function: What sorts them, such as ``MAX(...)`` and ``ORDER BY``.
        is_condition: Whether a condition is being read, whose values go nowhere.
        is_compound: Whether they belong to a UNION. Its order can only name its columns.
        is_direct: Whether nothing is done with a value before it is sorted.
    """

    use: Use = ""
    function: str = ""
    is_condition: bool = False
    is_compound: bool = False
    is_direct: bool = False


def find_wrong_amounts(
    db: sqlite3.Connection, sql: str, columns: Sequence[Column], reader: AmountReader
) -> str:
    """Return what to change if *sql* calculates with amounts that SQLite misreads.

    The names in a question don't tell whether a value was made a number before. So the question
    runs once with a look at each value that gets into a calculation.

    Args:
        db: The database with the tables.
        sql: The question.
        columns: The columns of the tables that it reads.
        reader: What reads their amounts.

    Raises:
        sqlite3.Error: If that takes too long.
    """
    names = _Names.read(sql, columns)
    places = [place for place in _find_places(sql, names) if names.needs_a_look(place)]
    if not places and not reader.has_conflicts and not reader.has_mixes:
        return ""
    return _look_at_values(db, sql, places, names, reader) or reader.mistake


@dataclass(frozen=True, slots=True)
class _Names:
    """What the names in a question stand for, all in lower case.

    Attributes:
        wanted: The columns with amounts, also under a new name, and all that is calculated.
        amounts: Those of them that hold amounts, and not texts of which some look like one.
        settled: Those that SQLite sorts by their numbers.
        calculated: Those that aren't a column of a file.
        numbers: The columns that hold numbers.
        advice: How a question gets the numbers of a column.
    """

    wanted: Collection[str]
    amounts: Collection[str]
    settled: Collection[str]
    calculated: Collection[str]
    numbers: Collection[str]
    advice: Mapping[str, str]

    @classmethod
    def read(cls, sql: str, columns: Sequence[Column]) -> _Names:
        """Return the names in *sql*, for the *columns* of the tables that it reads."""
        texts = [column for column in columns if column.amount and column.seems_a_number]
        given = {column.name.lower() for column in columns}
        wanted = {column.name.lower() for column in texts}
        amounts = {column.name.lower() for column in texts if column.has_mostly_amounts}
        settled = wanted - {column.name.lower() for column in texts if not column.is_amount}
        calculated = set()
        for name, meaning in read_new_names(sql).items():
            is_new = name not in given
            if meaning.column:
                for known in (wanted, amounts, settled) if is_new else ():
                    known |= {name} if meaning.column in known else set()
                continue
            if is_new:
                wanted.add(name)
                calculated.add(name)
            if not meaning.is_number:
                amounts |= set() if amounts.isdisjoint(meaning.inside) else {name}
                settled -= {name}
        numbers = {column.name.lower() for column in columns if column.is_number}
        advice = {column.name.lower(): column.advise() for column in texts}
        return cls(wanted, amounts, settled, calculated, numbers, advice)

    def needs_a_look(self, place: _Place) -> bool:
        """Return whether SQLite could misread or missort what is there."""
        if place.is_text or not place.function or _NO_TEXT in place.limits:
            return True
        return place.name in self.amounts and not (place.is_direct and place.name in self.settled)


def _find_places(sql: str, names: _Names) -> Iterator[_Place]:
    """Yield each place where *sql* calculates with a column, or goes by its order."""
    words = [found for found in WORD.finditer(sql) if not found[0].startswith(("--", "/*"))]
    texts = ["", *(found[0].lower() for found in words), ""]
    ordered = find_ordered_items(sql)
    brackets = [_Bracket()]
    for number, found in enumerate(words, 1):
        word, bracket = texts[number], brackets[-1]
        if found.start() in ordered:
            yield from _find_ordered(sql, found, ordered[found.start()], names)
        elif word == "(":
            if texts[number - 1] in _MAKES_A_TEXT:
                yield from _find_text(sql, words, number, bracket, names)
            brackets.append(_open_bracket(texts, number, bracket, names))
        elif word == ")" and len(brackets) > 1:
            brackets.pop()
        elif word.strip('"`[]') in names.wanted and texts[number + 1] not in ("(", "."):
            first = number
            while texts[first - 1] == ".":
                first -= 2
            name = word.strip('"`[]')
            limits = _read_limits(sql, found.end(), is_text=name not in names.calculated)
            place = _Place(words[first - 1].start(), found.end(), name, "", limits)
            yield from _find_use(place, texts, (first, number), bracket, names)
        else:
            brackets[-1] = _go_on(word, bracket)


def _find_ordered(
    sql: str, found: re.Match[str], span: tuple[int, int], names: _Names
) -> Iterator[_Place]:
    """Yield the place of a word in an ``ORDER BY`` that stands for something else."""
    inside = [word.lower().strip('"`[]') for word in WORD.findall(sql[slice(*span)])]
    name = next((word for word in inside if word in names.amounts), "")
    is_column = len(inside) == 1 or (len(inside) == 3 and inside[1] == ".")
    if name or not is_column:
        yield _Place(
            *found.span(),
            name,
            _ORDER_BY,
            is_direct=is_column,
            stands_for=span,
            is_text=not is_column,
        )


def _find_text(
    sql: str, words: Sequence[re.Match[str]], number: int, bracket: _Bracket, names: _Names
) -> Iterator[_Place]:
    """Yield the place of a function that gives a text, if it is used like an amount.

    Args:
        sql: The question.
        words: Its words.
        number: The number of its open bracket, counted from 1.
        bracket: The bracket around it.
        names: What the names stand for.
    """
    texts = ["", *(found[0].lower() for found in words), ""]
    end = _find_in_bracket(texts, number, ")")
    use = _find_result_use(texts, (number - 1, end), bracket, names) if end else ""
    if not use:
        return
    inside = [text.strip('"`[]') for text in texts[number:end]]
    columns = [text for text in inside if text in names.advice]
    if not columns and use == "compared":
        return  # The caller refuses that for every text, and says why.
    column = _read_whole_name(sql, words[number - 1 : end - 1], columns[0]) if columns else ""
    is_clean = len(columns) == 1 and _CLEANS.issuperset(
        text for text, after in pairwise(inside) if after == "(" and text != "("
    )
    yield _Place(
        words[number - 2].start(),
        words[end - 1].end(),
        columns[0] if columns else "",
        {"sorted": bracket.function, "compared": _LIMIT}.get(use, ""),
        frozenset({_NO_TEXT}) if use == "compared" else frozenset(),
        is_text=True,
        cleaned=column if is_clean else "",
    )


def _read_whole_name(sql: str, words: Sequence[re.Match[str]], column: str) -> str:
    """Return the first word that names *column*, with the table in front of it, if any."""
    texts = [word[0].lower().strip('"`[]') for word in words]
    last = first = texts.index(column)
    while texts[first - 1] == ".":
        first -= 2
    return sql[words[first].start() : words[last].end()]


def _go_on(word: str, bracket: _Bracket) -> _Bracket:
    """Return what the values behind *word* are for, in the same bracket."""
    if word in ("case", "when", "then", "else", "end", ","):
        is_direct = word == "," and bracket.function == _ORDER_BY
        return replace(bracket, is_condition=word in ("case", "when"), is_direct=is_direct)
    if word == "select" or (word in _AFTER_THE_ORDER and bracket.function == _ORDER_BY):
        return _Bracket(is_compound=bracket.is_compound)
    if word in _NEXT_SELECT:
        return _Bracket(is_compound=True)
    if word == "order" and not bracket.is_compound:
        return _Bracket("sorted", _ORDER_BY, is_direct=True)
    return bracket


def _read_limits(sql: str, start: int, *, is_text: bool) -> frozenset[str]:
    """Return how the numbers are written that the value before *start* is compared with.

    Beside a column with texts, SQLite turns a number into a text. Beside a calculated text it
    doesn't, and then each text is above each number.
    """
    found = _LIMITS.match(sql, start) or (None if is_text else _EQUALS.match(sql, start))
    limits = [limit for limit in found.groups() if limit] if found else []
    if not all(is_amount(limit.strip("'")) for limit in limits):
        return frozenset()
    return frozenset(
        read_shape(limit.strip("'")) if is_text or limit[0] == "'" else _NO_TEXT for limit in limits
    )


def _makes_a_number(words: Sequence[str], start: int) -> bool:
    """Return whether the bracket at *start* is that of a function that takes numbers.

    A CAST to a number is one too, and so is a format such as ``%.2f``.
    """
    if words[start - 1] in ("printf", "format"):
        return bool(_FORMATS_A_NUMBER.search(words[start + 1]))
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


def _open_bracket(words: Sequence[str], start: int, around: _Bracket, names: _Names) -> _Bracket:
    """Return what the values in the bracket at *start* are for, by the words around it."""
    word = words[start - 1]
    if _makes_a_number(words, start):
        return _Bracket("number")
    is_name = word not in _NO_FUNCTIONS and (word[:1].isalnum() or word[:1] in ('"', "_", "`", "["))
    if word not in _PASSES_ON | _SORTS and is_name:
        return _Bracket()
    end = _find_in_bracket(words, start, ")")
    use: Use = _find_result_use(words, (start - is_name, end), around, names)
    if word in _SORTS and use in ("", "sorted"):
        return _Bracket("sorted", f"{word.upper()}(...)", is_direct=not use)
    is_condition = word == "iif" and use != "compared"
    is_direct = not is_name and around.is_direct
    return _Bracket(use, around.function, is_condition=is_condition, is_direct=is_direct)


def _find_result_use(
    words: Sequence[str], span: tuple[int, int], around: _Bracket, names: _Names
) -> Use:
    """Return how the result of a function or of a bracket is used.

    Args:
        words: The words of the question.
        span: The places of its first and last word.
        around: The bracket around it.
        names: What the names stand for.
    """
    first, last = span
    if {words[first - 1], words[last + 1] if last else ""} & _CALCULATES:
        return "number"
    if last and _is_beside_a_number(words, span, names, with_literals=True):
        return "compared"
    return "" if around.is_condition else around.use


def _is_beside_a_number(
    words: Sequence[str], span: tuple[int, int], names: _Names, *, with_literals: bool
) -> bool:
    """Return whether a value is compared with something that SQLite holds as a number.

    Args:
        words: The words of the question.
        span: The places of the first and last word of the value.
        names: What the names stand for.
        with_literals: Whether a number in the question counts. Beside a column, SQLite makes it
            a text.
    """
    before, behind = span[0] - 1, span[1] + 1
    while words[before] in _BEFORE_A_COLUMN:  # Such as "price IN (SELECT DISTINCT price".
        before -= 1
    if before < span[0] - 1:
        before -= words[before] == "("
    if words[behind] in _COMPARES:
        while words[behind] in _BEFORE_A_COMPARED_VALUE | _BEFORE_A_COLUMN:
            behind += 1
        while words[behind + 1 : behind + 2] == ["."]:
            behind += 2
        other = words[behind]
    elif words[before] in _COMPARES:
        while words[before] in _BEFORE_A_COMPARED_VALUE:
            before -= 1
        other = words[before]
    else:
        return False
    is_literal = other[:1].isdecimal() or other in ("-", "+")
    return other.strip('"`[]') in names.numbers or other == "cast" or (with_literals and is_literal)


def _find_use(
    place: _Place, words: Sequence[str], span: tuple[int, int], bracket: _Bracket, names: _Names
) -> Iterator[_Place]:
    """Yield *place* with how the value of the column is used there, if that matters.

    Args:
        place: The place, with the limits that are written behind it.
        words: The words of the question.
        span: The places of the first and last word of the name.
        bracket: The bracket around it.
        names: What the names stand for.
    """
    before, after = words[span[0] - 1], words[span[1] + 1]
    limits, place = place.limits, replace(place, limits=frozenset())
    if before in _CALCULATES or after in _CALCULATES:
        yield place
    elif _is_beside_a_number(words, span, names, with_literals=False):
        yield replace(place, function=_LIMIT, limits=frozenset({_NO_TEXT}))
    elif before in _COMPARES or after in _COMPARES:
        if limits:
            yield replace(place, function=_LIMIT, limits=limits, is_direct=True)
    elif bracket.is_condition or not bracket.use:
        return
    elif bracket.use == "compared":
        yield replace(place, function=_LIMIT, limits=frozenset({_NO_TEXT}))
    else:
        is_direct = bracket.is_direct and after in _BEHIND_A_TERM
        function = bracket.function if bracket.use == "sorted" else ""
        yield replace(place, function=function, is_direct=is_direct)


@dataclass(slots=True)
class _Look:
    """Looks at the values that get into the calculations of a question.

    Attributes:
        places: The places in the question.
        names: What the names there stand for.
        reader: What reads the amounts.
        sql: The question.
        mistake: What to change, or empty.
        shapes: How the amounts are written that a function sorts, by the number of its place.
        codes: The places where it sorts codes, such as phone numbers.
    """

    places: Sequence[_Place]
    names: _Names
    reader: AmountReader
    sql: str
    mistake: str = ""
    shapes: dict[int, set[str]] = field(default_factory=dict)
    codes: set[int] = field(default_factory=set)

    def at_number(self, place: int, value: Value, cell: Value = None) -> Value:
        """Pass on a value, and end the question if SQLite reads another number in it.

        Args:
            place: The number of the place.
            value: The value that SQLite reads.
            cell: The amount in the file that it was made of, if it should be the same.
        """
        if not isinstance(value, str):
            return value
        text = value.strip()
        amount = cell.strip() if isinstance(cell, str) else text
        number, found = self.reader.find_number(amount), read_like_sqlite(text)
        is_other = isinstance(cell, str) and number is not None and abs(number) != abs(found)
        if number is not None and number < 0 < found and not minds_the_sign(self.sql, amount):
            is_other = True
        if mix := self._find_mix(text, amount):
            self.mistake = describe_mix(*mix)
            raise ValueError
        if is_misread(text) or is_other:
            advice = self._advise(self.places[place])
            if number is not None:  # The first amount of the column can have another sign.
                call, _, example = advice.partition(", which is ")
                advice = f"{call}, which is {number:.15g} for {amount!r}"
                advice += f" and {example}" if example[:1] == "-" and number >= 0 else ""
            self.mistake = _MISREAD.format(amount=text, advice=advice)
            raise ValueError  # The rest of the question isn't needed.
        return value

    def _find_mix(self, text: str, amount: str) -> tuple[str, list[Unit]] | None:
        """Return the column of an amount if it would be added up with ones in other units.

        Args:
            text: The value.
            amount: The amount in the file, from which the question can have removed the unit.
        """
        mix = self.reader.find_mix(find_unit_of(amount)) if is_amount(amount) else None
        has_its_unit = find_unit_of(text) is not None
        return mix if mix and (has_its_unit or not tells_units_apart(self.sql, mix[1])) else None

    def at_sorted(self, place: int, value: Value) -> Value:
        """Pass on a value, and note how it is written."""
        if isinstance(value, str) and holds_a_number(value.strip()):
            if _CODE.fullmatch(value.strip()):
                self.codes.add(place)
            self.shapes.setdefault(place, set()).add(read_shape(value.strip()))
        return value

    def finish(self) -> str:
        """Return what to change, after the question has read all values."""
        for number, shapes in self.shapes.items():
            place = self.places[number]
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

    def _advise(self, place: _Place) -> str:
        return self.names.advice.get(place.name, f"to_number({place.name or '...'})")


def _look_at_values(
    db: sqlite3.Connection,
    sql: str,
    places: Sequence[_Place],
    names: _Names,
    reader: AmountReader,
) -> str:
    look = _Look(places, names, reader, sql)
    db.create_function("look_at_number", 2, look.at_number)
    db.create_function("look_at_number", 3, look.at_number)
    db.create_function("look_at_sorted", 2, look.at_sorted)
    try:
        for _row in db.execute(_add_looks(sql, places)):
            pass
    except sqlite3.Error as exc:
        # A question that wasn't looked at to the end can be wrong too.
        if "interrupted" in str(exc) and not look.mistake:
            raise
        if not look.mistake and not reader.mistake:
            return look.explain_failure(db, sql)
    return look.finish()


def _add_looks(sql: str, places: Sequence[_Place], span: tuple[int, int] | None = None) -> str:
    """Return *sql*, or a *span* of it, with a function around the value at each place."""
    first, last = span or (0, len(sql))
    edits: list[tuple[int, int, str]] = []
    for number, place in enumerate(places):
        if not first <= place.start < last:
            continue
        kind = "sorted" if place.function else "number"
        cell = f", {place.cleaned}" if place.cleaned and not place.function else ""
        before, behind = f"look_at_{kind}({number}, ", f"{cell})"
        if place.limits and _NO_TEXT not in place.limits:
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
