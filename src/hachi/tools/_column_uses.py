"""Read what a question does with some columns: sort them, compare them, or look at their text."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hachi.tools._select_items import (
    TAKES_THE_FIRST,
    WORD,
    find_ordered_items,
    read_column_name,
    read_new_names,
    unquote,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from hachi.tools._file_table import Column
    from hachi.tools._table_questions import Finding

    Meanings = Mapping[str, frozenset[str]]

_GOES_BY_SIZE = frozenset(
    {"sum", "avg", "total", "min", "max", "abs", "round", "ceil", "ceiling", "floor", "trunc"}
    | {"mod", "sign", "sqrt", "pow", "power"}
)
_PASSES_ON = frozenset(
    {"coalesce", "ifnull", "nullif", "iif", "lag", "lead", "nth_value", "first_value", "last_value"}
)
# What these give for an amount is the same for its number. Any other function gets the text.
KEEPS_THE_VALUE = _GOES_BY_SIZE | _PASSES_ON | {"", "count", "to_number", "cast"}
_KEYWORDS_BEFORE_A_BRACKET = frozenset(
    {"select", "by", "where", "and", "or", "on", "having", "when", "then", "else", "case", "in"}
    | {"between", "not", "from", "join", "as", "over", "with", "distinct", "all", "using"}
    | {"filter", "values", "exists", "union", "except", "intersect", "limit", "offset", "is"}
)
_LOOKS_AT_THE_TEXT = frozenset({"like", "glob", "regexp", "match", "|"})
_TO_A_TEXT = frozenset({"text", "varchar", "char", "nvarchar", "clob", "blob"})
_SIGNS_OF_SIZE = frozenset("<>+-*/%") | {"between"}
_ASKS_FOR_SIZES = re.compile(
    r"<(?!>)|(?<!<)>|\bbetween\b|\b(?:min|max|sum|avg|total)\s*\(", re.IGNORECASE
)
_WORDS_IN_AN_ORDER = frozenset(
    {"by", "asc", "desc", "nulls", "first", "last", "collate", "nocase", "binary", "rtrim"}
    | {"case", "when", "then", "else", "end", "and", "or", "not", "is", "null", "in", "like"}
    | {"between", "distinct", "partition", "from", "where", "as", "offset", "true", "false"}
    | {"preceding", "following", "unbounded", "current", "row", "exclude"}
)
_MINDS_THE_MISSING = frozenset({"count", "coalesce", "ifnull", "nullif"})
_READS_A_VALUE = frozenset(  # These give nothing for a word, so it is missing for them, too.
    {"to_number", "to_date", "unit_of", "strftime", "date", "time", "datetime", "julianday"}
    | {"unixepoch"}
)
_IS_MISSING = re.compile(
    r"(?:is (?:not )?null|isnull|notnull|not null|(?:= =?|(?:< )?>|! =) ?'')(?: |$)"
)
_BEGINS_OR_ENDS_AN_ORDER = frozenset({"select", "order", "limit", "rows", "range", "groups"})


@dataclass(slots=True)
class Uses:
    """What a question does with some columns, whose names are in lower case.

    Attributes:
        read: Those that it names.
        as_texts: Those whose text it looks at.
        compared: Those that it calculates with, or asks to be above or below something.
        by_size: These, and those that it sorts to take the first ones.
        if_missing: Those that it counts, or asks whether they are missing.
        is_sorted_by_them: Whether the rows of the answer are sorted by one of them.
        limit: Where the ``LIMIT`` of the answer begins, or how long the question is.
    """

    limit: int
    read: set[str] = field(default_factory=set)
    as_texts: set[str] = field(default_factory=set)
    compared: set[str] = field(default_factory=set)
    by_size: set[str] = field(default_factory=set)
    if_missing: set[str] = field(default_factory=set)
    is_sorted_by_them: bool = False


def find_meanings(finding: Finding, columns: Collection[Column]) -> Meanings:
    """Return which of some columns are in each name of a question, in lower case.

    A name that a question gives and that isn't known, such as ``m`` in ``WITH t(m) AS``, is
    missing.
    """
    names = {column.name.lower() for table in finding.tables for column in table.columns}
    meanings: dict[str, frozenset[str]] = dict.fromkeys(names, frozenset())
    meanings.update({column.name.lower(): frozenset({column.name.lower()}) for column in columns})
    for name, meaning in read_new_names(finding.sql).items():
        inside = {meaning.column} if meaning.column else meaning.inside
        found = frozenset().union(*(meanings.get(word, frozenset()) for word in inside))
        meanings[name] = meanings.get(name, frozenset()) | found
    return meanings


def find_uses(sql: str, meanings: Meanings, keeping: Collection[str] = ()) -> Uses:
    """Return what a question does with the columns that are in some names.

    Args:
        sql: The question.
        meanings: Which of the columns are in each name.
        keeping: Further functions that don't take the text of a value apart.
    """
    return _Reader(sql, meanings, keeping).read()


class _Reader:
    """Reads a question word by word, and knows in which brackets it is."""

    def __init__(self, sql: str, meanings: Meanings, keeping: Collection[str]) -> None:
        self._sql = sql
        self._keep_the_value = KEEPS_THE_VALUE.union(keeping)
        self._meanings = meanings
        self._found = [each for each in WORD.finditer(sql) if not each[0].startswith(("--", "/*"))]
        self._words = ["", *(each[0].lower() for each in self._found), "", "", ""]
        self._ordered = find_ordered_items(sql)
        self._asks_for_sizes = bool(_ASKS_FOR_SIZES.search(sql))
        self._takes_the_first = bool(TAKES_THE_FIRST.search(sql))
        self._functions = [""]  # In front of each open bracket.
        self._is_in_order = [False]
        self._uses = Uses(limit=len(sql))

    def read(self) -> Uses:
        """Read the question to its end."""
        for number, word in enumerate(self._words[1:-3], 1):
            if word == "(":
                self._functions.append(self._find_function(number))
                self._is_in_order.append(self._is_in_order[-1])
            elif word == ")" and len(self._functions) > 1:
                self._functions.pop()
                self._is_in_order.pop()
            elif word in _BEGINS_OR_ENDS_AN_ORDER:
                self._go_on(word, number)
            elif columns := self._find_columns(word, number):
                self._note(columns, number)
        return self._uses

    def _find_function(self, number: int) -> str:
        """Return the function whose bracket is at a place, or an empty text."""
        before = self._words[number - 1]
        is_name = before[:1].isalnum() and before not in _KEYWORDS_BEFORE_A_BRACKET
        return before if is_name else ""

    def _go_on(self, word: str, number: int) -> None:
        self._is_in_order[-1] = word == "order"
        if len(self._is_in_order) == 1 and word == "limit":
            self._uses.limit = self._found[number - 1].start()

    def _find_columns(self, word: str, number: int) -> frozenset[str]:
        """Return the columns in a name, or in what a word of an ``ORDER BY`` stands for."""
        place = self._found[number - 1].start()
        before, after = self._words[number - 1], self._words[number + 1]
        names = [read_column_name(word, before, after)] if after != "(" else []
        if self._is_in_order[-1] and place in self._ordered:
            words = WORD.findall(self._sql[slice(*self._ordered[place])].lower())
            if words[:2] == ["count", "("] and words.index(")") == len(words) - 1:
                return frozenset()  # The order goes by a number, and not by what is counted.
            around = ["", *words, ""]
            names = [
                read_column_name(each, around[place], around[place + 2])
                for place, each in enumerate(words)
            ]
        elif self._is_in_order[-1] and self._is_unknown(word, number):
            return frozenset().union(*self._meanings.values())
        return frozenset().union(*(self._meanings.get(name, frozenset()) for name in names))

    def _is_unknown(self, word: str, number: int) -> bool:
        """Return whether nothing tells what a word of an ``ORDER BY`` stands for.

        That is so for a 2 behind ``SELECT *``, and for the names in ``WITH t(cat, m) AS``.
        """
        if word.isdecimal():
            return self._words[number - 1] in ("by", ",")
        is_name = word[:1].isalpha() or word[:1] in ('"', "_", "`", "[")
        is_known = unquote(word) in self._meanings or word in _WORDS_IN_AN_ORDER
        return is_name and not is_known and self._words[number + 1] not in ("(", ".")

    def _note(self, columns: frozenset[str], number: int) -> None:
        """Note what the question does with the columns in the word at a place."""
        first = number
        while self._words[first - 1] == ".":
            first -= 2
        before, after = self._words[first - 1], self._words[number + 1]
        self._uses.read |= columns
        if self._is_text(before, *self._words[number + 1 : number + 3]):
            self._uses.as_texts |= columns
        if self._asks_if_missing(before, number + 1):
            self._uses.if_missing |= columns
        is_unequal = "<>" in (
            self._words[first - 2] + before,
            after + self._words[number + 2],
        )
        is_at_least = self._words[first - 2] if before == "=" else ""  # In 100 <= price.
        is_by_size = not _GOES_BY_SIZE.isdisjoint(self._functions) or (
            not is_unequal and not _SIGNS_OF_SIZE.isdisjoint((before, after, is_at_least))
        )
        is_passed_on = not _PASSES_ON.isdisjoint(self._functions) or before in ("then", "else")
        is_counted = "count" in self._functions
        is_ranked = self._is_in_order[-1] and self._takes_the_first and not is_counted
        if is_by_size or (is_passed_on and self._asks_for_sizes):
            self._uses.compared |= columns
        if is_ranked or not columns.isdisjoint(self._uses.compared):
            self._uses.by_size |= columns
        self._uses.is_sorted_by_them |= self._is_in_order[0] and not is_counted

    def _asks_if_missing(self, before: str, after: int) -> bool:
        """Return whether a missing value matters, by the words from a place behind the value."""
        if self._words[after] == "as" or not _READS_A_VALUE.isdisjoint(self._functions):
            return False
        is_alone = before in ("(", ",", "distinct") and self._words[after] in (")", ",")
        if is_alone and not _MINDS_THE_MISSING.isdisjoint(self._functions):
            return True
        while self._words[after] == ")":
            after += 1
        return bool(_IS_MISSING.match(" ".join(self._words[after : after + 3])))

    def _is_text(self, before: str, after: str, behind: str) -> bool:
        """Return whether the question looks at the text of a value, by the words around it."""
        return (
            not self._keep_the_value.issuperset(self._functions)
            or not _LOOKS_AT_THE_TEXT.isdisjoint((before, after))
            or (after == "not" and behind in _LOOKS_AT_THE_TEXT)
            or (after == "as" and behind in _TO_A_TEXT)
        )
