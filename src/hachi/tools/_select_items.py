"""Read which new names a question in SQL gives, and to what."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

WORD = re.compile(
    r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/|\w+|[^\s\w]""",
    re.DOTALL,
)
_NAME = re.compile(r"""[^\W\d]\w*|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]""")
_ENDS_OF_A_LIST = frozenset(
    {"from", "where", "group", "having", "window", "order", "limit"}
    | {"union", "except", "intersect"}
)
_WORDS_BEFORE_A_VALUE = frozenset(
    {"and", "or", "not", "is", "in", "like", "glob", "regexp", "match", "between", "escape"}
    | {"collate", "over", "case", "when", "then", "else"}
)
_WORDS_THAT_ARE_NO_NAMES = frozenset({"end", "null", "true", "false"})
_CHOOSING_FUNCTIONS = frozenset({"coalesce", "ifnull", "nullif", "iif"})


@dataclass(frozen=True, slots=True)
class NewName:
    """What a question gives a new name to.

    Attributes:
        column: The column, in lower case, or empty if it is calculated.
        keeps_values: Whether it chooses between values, such as ``CASE`` and ``COALESCE``. Most
            of them are then the ones in the file.
    """

    column: str = ""
    keeps_values: bool = False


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
        name, meaning = _read_name(found[0]), _find_meaning(found[1])
        given[name] = min(given.get(name, meaning), meaning, key=_count_certainty)
    return given


def asks_for_all_columns(sql: str) -> bool:
    """Return whether a ``SELECT`` in *sql* asks for ``*``, also behind other columns."""
    return any(
        item[-1:] == ["*"] and (len(item) == 1 or item[-2] == ".") for item in _read_items(sql)
    )


def _count_certainty(meaning: NewName) -> int:
    return 2 if meaning.column else int(meaning.keeps_values)


def _read_items(sql: str) -> Iterator[list[str]]:
    """Yield the words of each thing that a ``SELECT`` asks for, with ``()`` for a bracket."""
    levels: list[list[str] | None] = [None]  # The item so far in each open bracket.
    for word in WORD.findall(sql):
        if word == "(":
            levels.append(None)
        elif word == ")" and len(levels) > 1:
            if item := levels.pop():
                yield item
            _add_word(levels[-1], "()")
        elif word.lower() == "select":
            levels[-1] = []
        elif (item := levels[-1]) is not None and (word == "," or word.lower() in _ENDS_OF_A_LIST):
            yield item
            levels[-1] = [] if word == "," else None
        else:
            _add_word(levels[-1], word)
    if levels[-1]:
        yield levels[-1]


def _add_word(item: list[str] | None, word: str) -> None:
    is_comment = word.startswith(("--", "/*"))
    if item is not None and not is_comment and (item or word.lower() not in ("distinct", "all")):
        item.append(word)


def _split_item(item: Sequence[str]) -> tuple[str, Sequence[str]] | None:
    """Return the new name in an item and what gets it, or None if it keeps its name."""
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


def _find_meaning(value: Sequence[str]) -> NewName:
    if value and _NAME.fullmatch(value[-1]) and (len(value) == 1 or value[-2] == "."):
        return NewName(column=_read_name(value[-1]))
    words = [word.lower() for word in value]
    chooses = words[:1] == ["case"] and words[-1:] == ["end"]
    chooses = chooses or (len(words) == 2 and words[0] in _CHOOSING_FUNCTIONS)
    return NewName(keeps_values=chooses)


def _read_name(name: str) -> str:
    return name.strip('"`[]').replace('""', '"').lower()
