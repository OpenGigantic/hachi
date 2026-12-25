"""Read which new names a question in SQL gives, and to what."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

# For SQLite, each sign beyond ASCII is a letter, such as that of the euro in a name.
_LETTER = r"(?:[\w$]|[^\x00-\x7f])"
_IN_QUOTES = r"""\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]"""
WORD = re.compile(
    rf"""'(?:[^']|'')*'|{_IN_QUOTES}|--[^\n]*|/\*.*?\*/|{_LETTER}+|[^\s\w]""", re.DOTALL
)
# If a question does none of these, it shows all rows, and the order of some hides nothing.
TAKES_THE_FIRST = re.compile(r"\b(?:limit|over|group_concat|string_agg)\b", re.IGNORECASE)
_NAME = re.compile(rf"(?![0-9]){_LETTER}+|{_IN_QUOTES}")
_ENDS_OF_A_LIST = frozenset(
    {"from", "where", "group", "having", "window", "order", "limit"}
    | {"union", "except", "intersect"}
)
_WORDS_BEFORE_A_VALUE = frozenset(
    {"and", "or", "not", "is", "in", "like", "glob", "regexp", "match", "between", "escape"}
    | {"collate", "over", "case", "when", "then", "else"}
)
_WORDS_THAT_ARE_NO_NAMES = frozenset({"end", "null", "true", "false"})
_SORTERS = frozenset({"order", "group"})
_OPERATORS = frozenset({"union", "except", "intersect"})
_WORDS_OF_AN_ORDER = frozenset({"by", "asc", "desc", "nulls", "first", "last"})
_NEVER_A_NAME = frozenset(  # SQLite takes these as a name only in quotes.
    {"select", "from", "where", "group", "order", "having", "limit", "as", "on", "case", "when"}
    | {"then", "else", "and", "or", "not", "is", "in", "between", "union", "join", "distinct"}
)
# These can be a column without quotes. Then they are where a value begins, and not behind one.
_ALSO_A_NAME = frozenset(
    {"by", "end", "offset", "like", "glob", "asc", "desc", "nulls", "over", "partition", "with"}
)
_BEFORE_A_VALUE = frozenset("(,.=<>!+-*/%|") | {
    *("select", "distinct", "by", "where", "and", "or", "not", "case", "when", "then", "else"),
    *("having", "between", "on", "in", "like", "glob", "is"),
}
_NUMBER_MAKERS = frozenset({"to_number", "sum", "avg", "total", "count", "abs", "round", "length"})
_CALCULATES = frozenset("+-*/%")
_TO_A_NUMBER = re.compile(r"\bas\s+(?:int|real|num|dec|float|double)[^()]*\)$", re.IGNORECASE)
_CHOOSING_FUNCTIONS = frozenset({"coalesce", "ifnull", "nullif", "iif"})


@dataclass(frozen=True, slots=True)
class NewName:
    """What a question gives a new name to.

    Attributes:
        column: The column, in lower case, or empty if it is calculated.
        keeps_values: Whether it chooses between values, such as ``CASE`` and ``COALESCE``. Most
            of them are then the ones in the file.
        is_number: Whether it is certainly a number, such as a sum.
        inside: Every word in it, in lower case and without quotes.
    """

    column: str = ""
    keeps_values: bool = False
    is_number: bool = False
    inside: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class _Word:
    """A word of a question, or ``()`` for a whole bracket, with its place."""

    text: str
    start: int
    end: int


@dataclass(slots=True)
class _Level:
    """What was read of a ``SELECT``, or of a bracket without one.

    Attributes:
        start: Where it begins.
        items: The things that it asks for.
        item: The one that is being read.
        term: What is being read of its ``ORDER BY`` or ``GROUP BY``.
        sorter: Which of the two that is.
        lone_words: Each word that is a whole term there, with its sorter.
        is_compound: Whether it belongs to a ``UNION``.
    """

    start: int
    items: list[list[_Word]] = field(default_factory=list)
    item: list[_Word] | None = None
    term: list[_Word] | None = None
    sorter: str = ""
    lone_words: list[tuple[str, _Word]] = field(default_factory=list)
    is_compound: bool = False

    def read(self, word: _Word) -> None:
        """Go on by one word or bracket."""
        text = word.text.lower()
        self.is_compound = self.is_compound or text in _OPERATORS
        if text in _SORTERS:
            self.finish()
            self.sorter, self.term = text, []
        elif text == "select":
            self.item = []
        elif self.item is not None and (text == "," or text in _ENDS_OF_A_LIST):
            self.items.append(self.item)
            self.item = [] if text == "," else None
        elif self.term is not None:
            self._read_order(word, text)
        elif self.item is not None and (self.item or text not in ("distinct", "all")):
            self.item.append(word)

    def _read_order(self, word: _Word, text: str) -> None:
        if text in (",", "limit", ";", "having", "window"):
            self.finish()
            self.term = [] if text == "," else None
        elif self.term is not None and text not in _WORDS_OF_AN_ORDER:
            self.term.append(word)

    def finish(self) -> None:
        """End what is being read."""
        if self.item:
            self.items.append(self.item)
            self.item = None
        if self.term is not None and len(self.term) == 1:
            self.lone_words.append((self.sorter, self.term[0]))


def read_new_names(sql: str) -> dict[str, NewName]:
    """Return the names, in lower case, that *sql* gives to the things that it asks for.

    A name that is given more than once, such as in a nested ``SELECT``, counts as calculated if
    one of them is.
    """
    given: dict[str, NewName] = {}
    for item in _read_items(sql):
        found = _split_item(item)
        if found is None:
            continue
        name, value = _read_name(found[0]), item[: len(found[1])]
        meaning = _find_meaning(found[1], sql[value[0].start : value[-1].end] if value else "")
        given[name] = min(given.get(name, meaning), meaning, key=_count_certainty)
    return given


def asks_for_all_columns(sql: str) -> bool:
    """Return whether a ``SELECT`` in *sql* asks for ``*``, also behind other columns."""
    return any(
        item[-1:] and item[-1].text == "*" and (len(item) == 1 or item[-2].text == ".")
        for item in _read_items(sql)
    )


def find_passed_on(sql: str) -> dict[tuple[int, int], tuple[str, str]]:
    """Return the columns that an inner ``SELECT`` in *sql* only passes on to the outer one.

    Returns:
        For the place of each one its name, and the name that it has from there on, both in lower
        case.
    """
    found = {}
    for item in (item for level in _read_levels(sql)[:-1] for item in level.items if item):
        split = _split_item(item)
        value = [word.text for word in item][: len(split[1]) if split else None]
        if value and _NAME.fullmatch(value[-1]) and (len(value) == 1 or value[-2] == "."):
            name = _read_name(value[-1])
            place = item[0].start, item[-1].end
            found[place] = name, _read_name(split[0]) if split else name
    return found


def find_ordered_items(sql: str, *, with_groups: bool = False) -> dict[int, tuple[int, int]]:
    """Return what the words in an ``ORDER BY`` stand for that are no column.

    ``ORDER BY 2`` goes by the second thing that the question asks for, and ``ORDER BY price`` by
    what it calls ``price``, also if there is such a column.

    Args:
        sql: The question.
        with_groups: Whether to return the words in a ``GROUP BY`` too.

    Returns:
        For the place of each such word where the thing begins and ends, without its new name.
    """
    found = {}
    for level in _read_levels(sql):
        if level.is_compound:  # Its order can only name its columns.
            continue
        items = [(item, _split_item(item)) for item in level.items if item]
        by_name = {_read_name(split[0]): item[: len(split[1])] for item, split in items if split}
        values = [item[: len(split[1])] if split else item for item, split in items]
        for sorter, word in level.lone_words:
            if sorter == "group" and not with_groups:
                continue
            if word.text.isdecimal():
                value = values[int(word.text) - 1] if 0 < int(word.text) <= len(values) else []
            else:
                value = by_name.get(_read_name(word.text), [])
            if value:
                found[word.start] = (value[0].start, value[-1].end)
    return found


def _count_certainty(meaning: NewName) -> int:
    return 2 if meaning.column else int(meaning.keeps_values)


def _read_items(sql: str) -> Iterator[list[_Word]]:
    """Yield the words of each thing that a ``SELECT`` asks for, with ``()`` for a bracket."""
    return (item for level in _read_levels(sql) for item in level.items if item)


def _read_levels(sql: str) -> list[_Level]:
    levels, done = [_Level(0)], []
    for found in WORD.finditer(sql):
        if found[0].startswith(("--", "/*")):
            continue
        if found[0] == "(":
            levels.append(_Level(found.start()))
        elif found[0] == ")" and len(levels) > 1:
            done.append(levels.pop())
            levels[-1].read(_Word("()", done[-1].start, found.end()))
        else:
            levels[-1].read(_Word(found[0], found.start(), found.end()))
    done += reversed(levels)
    for level in done:
        level.finish()
    return done


def _split_item(words: Sequence[_Word]) -> tuple[str, Sequence[str]] | None:
    """Return the new name in an item and what gets it, or None if it keeps its name."""
    item = [word.text for word in words]
    if len(item) < 2 or not _NAME.fullmatch(item[-1]):
        return None
    before = item[-2].lower()
    if before == "as":
        return item[-1], item[:-2]
    is_value = before == "()" or before[0] == "'" or before[0].isalnum() or _NAME.match(before)
    if not is_value or before in _WORDS_BEFORE_A_VALUE:
        return None
    if item[-1].lower() in _WORDS_THAT_ARE_NO_NAMES:
        return None
    return item[-1], item[:-1]


def _find_meaning(value: Sequence[str], text: str) -> NewName:
    """Return what the words of a *value* mean, whose *text* has the words in its brackets too."""
    if value and _NAME.fullmatch(value[-1]) and (len(value) == 1 or value[-2] == "."):
        return NewName(column=_read_name(value[-1]))
    words = [word.lower() for word in value]
    chooses = words[:1] == ["case"] and words[-1:] == ["end"]
    chooses = chooses or (len(words) == 2 and words[0] in _CHOOSING_FUNCTIONS)
    is_number = not chooses and (words[0] in _NUMBER_MAKERS or not _CALCULATES.isdisjoint(words))
    is_number = is_number or (words[:1] == ["cast"] and bool(_TO_A_NUMBER.search(text)))
    inside = frozenset(_read_name(word) for word in WORD.findall(text))
    return NewName(keeps_values=chooses, is_number=is_number, inside=inside)


def write_backticks(sql: str) -> str:
    """Return a question with its names in backticks, which SQLite never takes for texts."""

    def _replace(word: re.Match[str]) -> str:
        return f"`{unquote(word[0]).replace('`', '``')}`" if word[0][0] == '"' else word[0]

    return WORD.sub(_replace, sql)


def unquote(name: str) -> str:
    """Return a name without the quotes or brackets around it, which can be a part of it too."""
    if name[:1] in ('"', "`") and name[-1:] == name[:1] and len(name) > 1:
        return name[1:-1].replace(name[0] * 2, name[0])
    return name[1:-1] if name[:1] == "[" and name[-1:] == "]" else name


def read_column_name(word: str, before: str, after: str) -> str:
    """Return the name in a word of a question in lower case, or nothing for a word of SQL.

    Args:
        word: The word.
        before: The word in front of it, in lower case.
        after: The one behind it.
    """
    text = word.lower()
    if text in _NEVER_A_NAME or (text in _ALSO_A_NAME and before not in _BEFORE_A_VALUE):
        return ""
    return "" if text == "partition" and after == "by" else _read_name(word)


def _read_name(name: str) -> str:
    return unquote(name).lower()
