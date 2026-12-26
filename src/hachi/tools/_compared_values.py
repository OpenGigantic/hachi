"""Find the values in a question for which it matters whether two of them are exactly the same.

These are the ones beside ``=``, ``<``, or ``BETWEEN``, those of ``DISTINCT`` and ``GROUP BY``, what
``CAST(... AS INTEGER)`` cuts, and the terms of an ``ORDER BY`` that have another one behind them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.tools._operands import find_partner, read_words

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

_SIGNS = frozenset("<>=!")
_COMPARE = frozenset({"=", "==", "<", ">", "<=", ">=", "<>", "!="})
_ENDS_A_VALUE = _SIGNS | frozenset(
    {"", ",", ";", "(", ")", "select", "distinct", "all", "from", "where", "group", "order", "by"}
    | {"having", "window", "limit", "offset", "as", "on", "case", "when", "then", "else", "end"}
    | {"and", "or", "not", "is", "in", "between", "like", "glob", "collate", "asc", "desc"}
    | {"nulls", "union", "except", "intersect", "join", "left", "inner", "rows", "range", "groups"}
)
_OPENS, _CLOSES = frozenset({"(", "case"}), frozenset({")", "end"})
_CUTS = frozenset({"floor", "ceil", "ceiling", "trunc", "sign"})
_TIES = frozenset({"rank", "dense_rank", "percent_rank", "cume_dist"})
_ORDER_WORDS = frozenset({"asc", "desc", "nulls", "first", "last"})


def find_compared_values(sql: str) -> list[tuple[int, int]]:
    """Return where these values are in a question, without texts and numbers that it writes."""
    words, spans = read_words(sql)
    found = {
        (first, last)
        for place in range(1, len(words) - 2)
        for first, last in (*_find_beside(words, spans, place), *_find_in_list(words, place))
        if first <= last and not all(map(_is_constant, words[first : last + 1]))
    }
    return sorted((spans[first][0], spans[last][1]) for first, last in found)


def find_comparisons(sql: str) -> list[list[tuple[int, int]]]:
    """Return where the values are that a question compares with each other.

    These are both sides of ``<``, and the value before ``IN``, ``BETWEEN``, or ``LIKE`` with the
    ones behind it. For ``CASE month WHEN '01'``, they are the month and what is behind each
    ``WHEN``.
    """
    words, spans = read_words(sql)
    groups = (list(_find_compared(words, spans, place)) for place in range(1, len(words) - 2))
    return [
        [(spans[first][0], spans[last][1]) for first, last in group]
        for group in groups
        if len(group) > 1 and all(first <= last for first, last in group)
    ]


def _find_compared(
    words: Sequence[str], spans: Sequence[tuple[int, int]], place: int
) -> Iterator[tuple[int, int]]:
    """Yield the first and the last word of each value that the word at a place compares."""
    word, end = words[place], place - 1 - (words[place - 1] == "not")
    if word in _SIGNS or word == "between":
        yield from _find_beside(words, spans, place)
    elif word in {"like", "glob"}:
        yield _find_start(words, end), end
        yield place + 1, _find_end(words, place + 1)
    elif word == "in" and words[place + 1] == "(" and words[place + 2] != "select":
        yield _find_start(words, end), end
        yield from _find_items(words, place + 2)
    elif word == "case" and words[place + 1] != "when":
        last = _find_end(words, place + 1)
        yield place + 1, last
        while words[last + 1] == "when":
            yield last + 2, _find_end(words, last + 2)
            last = _find_end(words, _find_end(words, last + 2) + 2)


def _find_beside(
    words: Sequence[str], spans: Sequence[tuple[int, int]], place: int
) -> Iterator[tuple[int, int]]:
    """Yield the first and the last word of the values beside a sign or ``BETWEEN``."""
    word, before = words[place], words[place - 1]
    if word in _SIGNS and not (before in _SIGNS | {"-"} and spans[place - 1][1] == spans[place][0]):
        last = place
        while words[last + 1] in _SIGNS and spans[last][1] == spans[last + 1][0]:
            last += 1
        if "".join(words[place : last + 1]) in _COMPARE:
            yield _find_start(words, place - 1), place - 1
            yield last + 1, _find_end(words, last + 1)
    elif word == "between":
        end = place - 1 - (before == "not")
        yield _find_start(words, end), end
        middle = _find_end(words, place + 1)
        yield place + 1, middle
        yield middle + 2, _find_end(words, middle + 2)
    elif word == "%":
        yield _find_product(words, place - 1), place - 1


def _find_in_list(words: Sequence[str], place: int) -> Iterator[tuple[int, int]]:
    """Yield the same for the values behind ``DISTINCT`` and ``BY``, and in a function that cuts."""
    before, word = words[place - 1 : place + 1]
    if word == "distinct":
        yield from _find_items(words, place + 1)
    elif (before, word) == ("group", "by"):
        shown = [*_find_items(words, _find_select(words, place) + 1)]
        yield from (_find_shown(words, shown, each) for each in _find_items(words, place + 1))
    elif (before, word) == ("order", "by"):
        yield from _find_terms(words, place + 1, has_ties=_ranks(words, place))
    elif word == "(" and before in _CUTS | {"cast"}:
        last = _find_end(words, place + 1)
        if before != "cast" or "int" in words[last + 2]:
            yield place + 1, last


def _is_constant(word: str) -> bool:
    return word == "." or word[0] == "'" or word[0].isdecimal()


def _find_select(words: Sequence[str], place: int) -> int:
    """Return where the ``SELECT`` is to which the word at a place belongs."""
    depth = 0
    while place > 0 and (depth or words[place] != "select"):
        depth += (words[place] in _CLOSES) - (words[place] in _OPENS)
        place -= 1
    return place


def _find_shown(
    words: Sequence[str], shown: Sequence[tuple[int, int]], term: tuple[int, int]
) -> tuple[int, int]:
    """Return the item that a term means by its number, as in ``GROUP BY 1``, or the term."""
    first, last = term
    is_a_number = first == last and words[first].isdecimal()
    number = int(words[first]) if is_a_number else 0
    return shown[number - 1] if 0 < number <= len(shown) else term


def _find_start(words: Sequence[str], last: int) -> int:
    """Return where the value that ends at *last* begins."""
    place, depth = last, 0
    while place > 0 and (depth or words[place] in _CLOSES or words[place] not in _ENDS_A_VALUE):
        depth += (words[place] in _CLOSES) - (words[place] in _OPENS)
        place -= 1
    return place + 1


def _find_end(words: Sequence[str], first: int) -> int:
    """Return where the value that begins at *first* ends."""
    place, depth = first, 0
    while words[place] and (depth or words[place] in _OPENS or words[place] not in _ENDS_A_VALUE):
        depth += (words[place] in _OPENS) - (words[place] in _CLOSES)
        place += 1
    return place - 1


def _find_product(words: Sequence[str], last: int) -> int:
    """Return where the value in front of a ``%`` begins, as in ``net * 100 % 5``."""
    start, place = _find_start(words, last), last
    while place > start:
        if words[place] == ")":
            place = find_partner(words, place, -1)
        elif words[place] in {"+", "-"} and words[place - 1] not in {"*", "/", "%", "("}:
            return place + 1
        place -= 1
    return start


def _find_items(words: Sequence[str], place: int) -> Iterator[tuple[int, int]]:
    """Yield each item of a list, without the new name behind it."""
    while (last := _find_end(words, place)) >= place:
        yield place, last
        place = last + 1
        while words[place] not in {",", "(", ")", "from", "where", "having", "order", "limit", ""}:
            place += 1
        if words[place] != ",":
            return
        place += 1


def _find_terms(words: Sequence[str], place: int, *, has_ties: bool) -> Iterator[tuple[int, int]]:
    """Yield the terms of an order that have another one behind them, or all if ties count."""
    while (last := _find_end(words, place)) >= place:
        end = last + 1
        while words[end] in _ORDER_WORDS:
            end += 1
        if words[end] == "," or has_ties:
            yield place, last
        if words[end] != ",":
            return
        place = end + 1


def _ranks(words: Sequence[str], place: int) -> bool:
    """Return whether the order at a place is the one of ``RANK() OVER (...)``."""
    start = _find_start(words, place - 2) - 1
    while words[start] in {"by", ",", "partition"}:
        start = _find_start(words, start - 1) - 1
    if words[start - 1 : start + 1] != ["over", "("] or words[start - 2] != ")":
        return False
    return words[find_partner(words, start - 2, -1) - 1] in _TIES
