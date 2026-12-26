"""Find the values that a question calculates with, and put a function around each of them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.tools._select_items import WORD

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

_SIGNS = frozenset("+-*/%")
_ADDS_ROWS = frozenset({"sum", "avg", "total"})
_BEHIND_A_CALL = frozenset({"over", "filter"})
_NO_VALUE = frozenset(
    {"select", "distinct", "all", "from", "where", "group", "order", "by", "having", "limit"}
    | {"offset", "as", "on", "case", "when", "then", "else", "end", "and", "or", "not", "is", "in"}
    | {"between", "like", "glob", "union", "except", "intersect", "join", "values", "exists"}
    | {"null", "partition", "rows", "range", "groups", "over", "filter", "escape", "returning"}
)


_ALSO_NAMES = frozenset({"end", "offset", "filter", "over", "rows", "range", "groups", "partition"})
_ENDS_AN_ORDER = _NO_VALUE - {"case", "when", "then", "else", "end", "null"}


@dataclass(frozen=True, slots=True)
class Operation:
    """A calculation in a question.

    Attributes:
        sign: The sign, or the function that adds up the rows, in lower case.
        left: Where the value in front of the sign is, or the one in the function.
        right: Where the value behind the sign is.
        is_sorted: Whether it is what ``ORDER BY`` sorts by, as in ``ORDER BY -age``.
    """

    sign: str
    left: tuple[int, int] | None
    right: tuple[int, int] | None
    is_sorted: bool = False


def find_operations(sql: str) -> Iterator[Operation]:
    """Yield each calculation in a question, with the values right beside its sign.

    In ``a - b * c``, these are a and b, and b and c.
    """
    words, spans = read_words(sql)

    def show(first: int | None, last: int | None) -> tuple[int, int] | None:
        return (spans[first][0], spans[last][1]) if first and last else None

    for place, word in enumerate(words):
        if word in _SIGNS and words[place + 1] != ">":  # -> takes a value out of JSON.
            first, last = _find_start(words, place - 1), _find_end(words, place + 1)
            if last and (first or word == "-"):  # +x is x, also for a text.
                is_sorted = not first and _is_sorted(words, place)
                yield Operation(word, show(first, place - 1), show(place + 1, last), is_sorted)
        elif word in _ADDS_ROWS and words[place + 1] == "(":
            first = place + 2 + (words[place + 2] == "distinct")
            last = find_partner(words, place + 1, 1) - 1
            if first <= last and not _has_a_sign(words[first : last + 1]):
                yield Operation(word, show(first, last), None)


def read_words(sql: str) -> tuple[list[str], list[tuple[int, int]]]:
    """Return the words of a question in lower case, and where they are.

    The first word and the last two are empty. A name such as ``end`` in ``end - 5`` gets quotes,
    so that it isn't the end of a ``CASE``.
    """
    found = [word for word in WORD.finditer(sql) if not word[0].startswith(("--", "/*"))]
    words = _mark_names(["", *(word[0].lower() for word in found), "", ""])
    return words, [(0, 0), *(word.span() for word in found), *[(len(sql), len(sql))] * 2]


def put_around(sql: str, spans: Mapping[tuple[int, int], int], function: str) -> str:
    """Return a question with a call around some of its values.

    Args:
        sql: The question.
        spans: Where the values are, with the number that the call gets for each of them.
        function: The name of the function. It gets the number and the value.
    """
    edits = []
    for (start, end), number in spans.items():
        size = end - start
        edits.append((start, 1, -size, f"{function}({number}, "))  # The longest begins first.
        edits.append((end, 0, size, ")"))
    parts, done = [], 0
    for at, _, _, text in sorted(edits):
        parts += [sql[done:at], text]
        done = at
    return "".join([*parts, sql[done:]])


def _mark_names(words: list[str]) -> list[str]:
    """Return the words with quotes around such a name.

    SQLite takes such a word for a name where a value has to begin. ``CASE ... END``,
    ``LIMIT 5 OFFSET 2``, and ``SUM(x) OVER w`` have it behind a value.
    """
    for place, word in enumerate(words):
        before = words[place - 1] if place else ""
        if word in _ALSO_NAMES and before != ")" and not _is_a_value(before) and before != "end":
            words[place] = word if words[place + 1] == "by" else f'"{word}"'
    return words


def _is_sorted(words: Sequence[str], place: int) -> bool:
    """Return whether the term of an ``ORDER BY`` begins at *place*."""
    depth, last = 0, place - 1
    if words[last] not in {"by", ","}:
        return False
    while last > 1 and depth >= 0 and (depth or words[last] not in _ENDS_AN_ORDER):
        depth += (words[last] == ")") - (words[last] == "(")
        last -= 1
    return words[last - 1 : last + 1] == ["order", "by"]


def _is_a_value(word: str) -> bool:
    return (word[:1].isalnum() or word[:1] in tuple("\"'`[_$")) and word not in _NO_VALUE


def find_partner(words: Sequence[str], place: int, step: int) -> int:
    """Return where the bracket or CASE at *place* ends, or begins if *step* is -1, or 0."""
    begin, end = ("case", "end") if words[place] in {"case", "end"} else ("(", ")")
    depth = 0
    while 0 < place < len(words):
        depth += (words[place] == begin) - (words[place] == end)
        if depth == 0:
            return place
        place += step
    return 0


def _find_start(words: Sequence[str], last: int) -> int:
    """Return where the value that ends at *last* begins, or 0 if there is none."""
    word = words[last]
    if word == "end":
        first = find_partner(words, last, -1)
    elif words[last - 1] == "over" and _is_a_value(word):
        first = _find_start(words, last - 2)
    elif word == ")":
        first = find_partner(words, last, -1)
        if words[first - 1] in _BEHIND_A_CALL:
            first = _find_start(words, first - 2)
        elif first and _is_a_value(words[first - 1]):
            first -= 1
    else:
        first = last if _is_a_value(word) else 0
        while first and words[first - 1] == "." and _is_a_value(words[first - 2]):
            first -= 2
    if first and words[first - 1] == words[first - 2] == "|":
        return _find_start(words, first - 3)
    return first


def _find_end(words: Sequence[str], first: int) -> int:
    """Return where the value that begins at *first* ends, or 0 if there is none."""
    last, word = first, words[first]
    if word in {"case", "("}:
        last = find_partner(words, first, 1)
    elif word == "." and words[first + 1].isdecimal():
        last = first + 1
    elif not _is_a_value(word):
        return 0
    else:
        while words[last + 1] == ".":
            last += 2
        if words[last + 1] == "(":
            last = find_partner(words, last + 1, 1)
    while last and words[last + 1] in _BEHIND_A_CALL:
        has_a_bracket = words[last + 2] == "("
        last = find_partner(words, last + 2, 1) if has_a_bracket else last + 2
    if last and words[last + 1] == words[last + 2] == "|":
        return _find_end(words, last + 3)
    return last


def _has_a_sign(words: Sequence[str]) -> bool:
    """Return whether a value is calculated right in there, and not in a bracket within."""
    depth = 0
    for word in words:
        depth += (word == "(") - (word == ")")
        if depth == 0 and word in _SIGNS:
            return True
    return False
