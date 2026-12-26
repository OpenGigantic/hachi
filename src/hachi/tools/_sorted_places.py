"""Find the places in a question in SQL where the order of the values matters.

These are the terms of an ``ORDER BY``, also in a window, what ``MIN`` and ``MAX`` choose from, and
what stands before ``<``, ``>``, or ``BETWEEN``. SQLite takes ``COLLATE`` behind each of them, so a
question can run again with another order there.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from hachi.tools._select_items import WORD, unquote

if TYPE_CHECKING:
    import re
    from collections.abc import Mapping

_CHOOSE = frozenset({"min", "max"})
_BEGINS_A_FRAME = frozenset({"rows", "range", "groups"})
_ENDS_AN_ORDER = _BEGINS_A_FRAME | {"limit", "union", "except", "intersect"}
_ENDS_A_TERM = _ENDS_AN_ORDER | {",", ")", ";", "asc", "desc", "nulls"}
_ENDS_AN_OPERAND = _ENDS_A_TERM | {"and", "or", "then", "else", "when", "end", "group", "order"}
_NO_FUNCTIONS = frozenset(
    {"where", "and", "or", "not", "on", "having", "when", "then", "else", "case", "select", "all"}
    | {"distinct", "in", "by", "between", "as", "from", "join", "exists", "like", "glob", "values"}
)
_BELONGS_TO_A_CALL = frozenset({"over", "filter"})
_OPENS, _CLOSES = frozenset({"(", "case"}), frozenset({")", "end"})
_BELONGS_TO_A_VALUE = _BELONGS_TO_A_CALL | {"(", "."}
_SIGNS = frozenset("<>=-")
_BEFORE_A_VALUE = frozenset({"-", "+", "~", "not"})
_COMPARES = frozenset({"<", "<=", ">", ">="})


class Place(NamedTuple):
    """An expression whose order matters, by where it begins and ends in the question."""

    start: int
    end: int


@dataclass(slots=True)
class _Bracket:
    """What was read of a bracket, or of the question outside of all.

    Attributes:
        start: Where it begins, with the name of its function.
        chooses: Whether it is that of ``MIN`` or ``MAX``.
        term: The first word of the term or value that is being read there.
        is_order: Whether that belongs to an ``ORDER BY``.
        is_list: Whether it has a comma.
    """

    start: int
    chooses: bool = False
    term: int = -1
    is_order: bool = False
    is_list: bool = False


@dataclass(slots=True)
class _Reader:
    """Reads the words of a question from left to right."""

    words: list[re.Match[str]]
    texts: list[str]
    brackets: list[_Bracket] = field(default_factory=lambda: [_Bracket(0)])
    closed: dict[int, _Bracket] = field(default_factory=dict)
    found: set[Place] = field(default_factory=set)

    def read(self, number: int) -> None:
        text, bracket = self.texts[number], self.brackets[-1]
        if bracket.term >= 0 and text in _ENDS_A_TERM:
            self.finish(bracket.term, number)
            goes_on = text == "," and (bracket.is_order or bracket.chooses)
            bracket.term = number + 1 if goes_on else -1
            bracket.is_order = bracket.is_order and text not in _ENDS_AN_ORDER
        elif bracket.is_order and text == "," and bracket.term < 0:
            bracket.term = number + 1  # Behind DESC.
        if text == "by" and self._look_back(number) == "order":
            bracket.term, bracket.is_order = number + 1, True
        elif text == "(":
            self._open(number)
        elif text == ")" and len(self.brackets) > 1:
            self.closed[number] = self.brackets.pop()
        elif text == ",":
            bracket.is_list = True
        elif text in _SIGNS or text == "between":
            self._read_sign(number)

    def _look_back(self, number: int) -> str:
        return self.texts[number - 1] if number else ""

    def _open(self, number: int) -> None:
        function = self._look_back(number)
        is_call = function[:1].isalpha() and function not in _NO_FUNCTIONS
        chooses = function in _CHOOSE
        start = number - 1 if is_call else number
        self.brackets.append(_Bracket(start, chooses, number + 1 if chooses else -1))

    def _read_sign(self, number: int) -> None:
        """Note what stands before ``<``, ``>``, or ``BETWEEN``."""
        before, last = number - (self._look_back(number) == "not"), number
        if before > 1 and self.texts[before - 2] == "collate":
            return
        if self.texts[number] in _SIGNS:
            if self._is_beside(number - 1):
                return
            sign = self.texts[number]
            while self._is_beside(last):
                last += 1
                sign += self.texts[last]
            if sign not in _COMPARES or self._has_its_order(last + 1):
                return
        start = self._find_start(before - 1)
        if self.texts[number] in _SIGNS and start is not None and self._is_constant(start, before):
            start, before = last + 1, self._find_end(last + 1)  # A constant, as in 3 < x.
        if start is not None:
            self.finish(start, before)

    def _is_beside(self, number: int) -> bool:
        """Return whether a sign and the next one are parts of one, such as ``>=``."""
        if not 0 <= number < len(self.words) - 1:
            return False
        one, other = self.words[number], self.words[number + 1]
        return {one[0], other[0]} <= _SIGNS and one.end() == other.start()

    def _has_its_order(self, number: int) -> bool:
        """Return whether ``COLLATE`` stands in the value that begins there."""
        depth = 0
        for text in self.texts[number:]:
            depth += (text == "(") - (text == ")")
            if depth < 0 or (depth == 0 and text in _ENDS_AN_OPERAND):
                return False
            if text == "collate":
                return True
        return False

    def _is_constant(self, first: int, end: int) -> bool:
        """Return whether a value is a text or a number, such as ``3.9``."""
        texts = self.texts[first:end]
        return texts[0][0] == "'" or all(text == "." or text.isdecimal() for text in texts)

    def _find_start(self, last: int) -> int | None:
        """Return the first word of a value by its last one, or None for a list of values."""
        if last < 0 or self.texts[last] in _BEGINS_A_FRAME:
            return None
        start = last
        if self.texts[last] == "end":
            return self._find_case(last)
        while self.texts[start] == ")":
            bracket = self.closed.get(start)
            if not bracket or (bracket.is_list and self.texts[bracket.start] == "("):
                return None
            start = bracket.start
            if self.texts[start] not in _BELONGS_TO_A_CALL:
                break
            start -= 1
        while start > 1 and self.texts[start - 1] == ".":
            start -= 2
        return start

    def _find_case(self, end: int) -> int:
        """Return the number of the ``CASE`` that a word ends, or that word if it is a name."""
        depth = 0
        for number in range(end, -1, -1):
            depth += (self.texts[number] == "end") - (self.texts[number] == "case")
            if depth == 0:
                return number
        return end

    def _find_end(self, first: int) -> int:
        """Return the number of the word behind a value that begins with the *first* one."""
        while self.texts[first : first + 1] and self.texts[first] in _BEFORE_A_VALUE:
            first += 1
        if self.texts[first : first + 1] == ["x"] and self.texts[first + 1 : first + 2]:
            first += self.texts[first + 1][0] == "'"  # The bytes x'41'.
        depth = 0
        for number in range(first, len(self.texts)):
            text = self.texts[number]
            is_new = not {text, self.texts[number - 1]} & _BELONGS_TO_A_VALUE
            if depth == 0 and number > first and is_new:
                return number
            depth += (text in _OPENS) - (text in _CLOSES)
            if depth < 0:
                return number
        return len(self.texts)

    def finish(self, first: int, end: int) -> None:
        """Note the words from *first* to the one before *end*, if they don't name an order."""
        texts = self.texts[first:end]
        if texts and texts != ["*"] and "collate" not in texts[-2:]:
            self.found.add(Place(self.words[first].start(), self.words[end - 1].end()))


def find_sorted_places(sql: str) -> list[Place]:
    """Return where the order of the values matters, except where ``COLLATE`` says it."""
    words = [word for word in WORD.finditer(sql) if not word[0].startswith(("--", "/*"))]
    reader = _Reader(words, [word[0].lower() for word in words])
    for number in range(len(words)):
        reader.read(number)
    bracket = reader.brackets[0]
    if bracket.term >= 0:
        reader.finish(bracket.term, len(words))
    return sorted(reader.found, key=lambda place: place.end)


def find_sorted_names(sql: str, meanings: Mapping[str, frozenset[str]]) -> dict[Place, str]:
    """Return the same places if a column stands there alone, also under another name.

    Args:
        sql: The question.
        meanings: Which columns are in each name of the question.

    Returns:
        For each place one of the columns in its name.
    """
    names = {}
    for place in find_sorted_places(sql):
        words = WORD.findall(sql[place.start : place.end])
        is_a_name = len(words) == 1 or words[1:-1] == ["."]
        if is_a_name and (columns := meanings.get(unquote(words[-1]).lower())):
            names[place] = min(columns)
    return names


def write_orders(sql: str, names: Mapping[Place, str]) -> str:
    """Return a question that compares by the order with that name at each of these places."""
    for place in sorted(names, key=lambda place: place.end, reverse=True):
        sql = f"{sql[: place.end]} COLLATE {names[place]}{sql[place.end :]}"
    return sql
