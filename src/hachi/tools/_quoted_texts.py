"""Find out what the texts in the quotes of a question are compared with."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.tools._file_table import quote
from hachi.tools._select_items import WORD, unquote

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

_BETWEEN_VALUES = frozenset(
    {"not", "in", "between", "and", "is", "distinct", "from", "like", "glob", "regexp", "match"}
)
_COMPARES = frozenset({"=", "<", ">", "!", "between", "is", "not"})


@dataclass(frozen=True, slots=True)
class QuotedText:
    """A text in the quotes of a question.

    Attributes:
        found: Where it is.
        before: The word or the sign in front of it.
        after: The one behind it.
        name: What it is compared with: a column, or the last name in front of it.
        function: The function around that name, such as ``strftime``, or empty.
        form: The first text in quotes in that function, such as ``%d.%m.%Y``, or empty.
        inside: The function that gets the text itself, or empty.
    """

    found: re.Match[str]
    before: str
    after: str
    name: str
    function: str
    form: str
    inside: str

    @property
    def text(self) -> str:
        """What is in the quotes."""
        return self.found[0][1:-1].replace("''", "'")


@dataclass(slots=True)
class _Bracket:
    function: str = ""
    form: str = ""


def write_name_pattern(name: str) -> str:
    """Return a pattern for the name of a column in a question, also with its table in front."""
    bare = rf"(?<![\w'\"]){re.escape(name)}(?![\w'\"(])"
    return rf"(?:\w+\s*\.\s*)?(?:{re.escape(quote(name))}|{bare})"


def read_quoted_texts(sql: str) -> Iterator[QuotedText]:
    """Yield each text in quotes, in the order of the question."""
    words = [found for found in WORD.finditer(sql) if not found[0].startswith(("--", "/*"))]
    open_ones, closed = [_Bracket()], _Bracket()
    last, before = "", ""
    cases: list[
        tuple[str, _Bracket]
    ] = []  # What each open CASE compares with the texts behind WHEN.
    for place, found in enumerate(words):
        word = found[0].lower()
        if word[0] == "'":
            after = words[place + 1][0].lower() if place + 1 < len(words) else ""
            name, function = last, closed
            if after in _COMPARES and before not in _COMPARES:
                name, function = _find_next(words[place + 1 :]) or (last, closed)
            inside = open_ones[-1]
            yield QuotedText(
                found, before, after, name, function.function, function.form, inside.function
            )
            inside.form = inside.form or found[0][1:-1]
        elif word == "(":
            is_call = before[:1].isalpha() and words[place - 1].end() == found.start()
            is_call = is_call or before == "in"
            open_ones.append(_Bracket(before if is_call else ""))
        elif word == ")" and len(open_ones) > 1:
            closed = open_ones.pop()
        elif before == "case":
            value = None if word == "when" else _find_next(words[place:])
            cases.append(value or ("", _Bracket()))
        elif word == "end" and cases:
            cases.pop()
        elif word == "when" and cases:
            last, closed = cases[-1]
        elif (word[0].isalpha() or word[0] in '"`[_') and word not in _BETWEEN_VALUES:
            last, closed = unquote(word), _Bracket()
        before = word


def _find_next(words: Sequence[re.Match[str]]) -> tuple[str, _Bracket] | None:
    """Return the name behind a comparison, as in ``'2.4.10' = version``, with its function."""
    names = [found[0].lower() for found in words]
    first = next((n for n, name in enumerate(names) if name not in _COMPARES), len(names))
    while names[first + 1 : first + 2] == ["."]:
        first += 2
    function = _Bracket()
    while names[first + 1 : first + 2] == ["("]:
        function = function if function.function else _Bracket(names[first])
        first += 2
        if names[first : first + 1] and names[first][0] == "'" and names[first + 1 :][:1] == [","]:
            function.form = function.form or names[first][1:-1]  # The form for strftime.
            first += 2
    if first >= len(names) or not (names[first][0].isalpha() or names[first][0] in '"`[_'):
        return None
    return unquote(names[first]), function
