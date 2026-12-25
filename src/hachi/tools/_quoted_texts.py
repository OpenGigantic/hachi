"""Find out what the texts in the quotes of a question are compared with."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.tools._select_items import WORD, unquote

if TYPE_CHECKING:
    import re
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
        is_joined: Whether ``||`` puts what that function gives together with another text.
        inside: The function that gets the text itself, or empty.
    """

    found: re.Match[str]
    before: str
    after: str
    name: str
    function: str
    form: str
    is_joined: bool
    inside: str

    @property
    def text(self) -> str:
        """What is in the quotes."""
        return self.found[0][1:-1].replace("''", "'")


@dataclass(slots=True)
class _Bracket:
    function: str = ""
    form: str = ""
    is_joined: bool = False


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
            of_function = function.function, function.form, function.is_joined
            yield QuotedText(found, before, after, name, *of_function, inside.function)
            inside.form = inside.form or found[0][1:-1]
        elif word == "(":
            is_call = before[:1].isalpha() and words[place - 1].end() == found.start()
            is_query = [each[0].lower() for each in words[place + 1 : place + 2]] == ["select"]
            is_call = not is_query and (is_call or before == "in")
            is_joined = is_call and [each[0] for each in words[max(place - 2, 0) : place - 1]] == [
                "|"
            ]
            open_ones.append(_Bracket(before if is_call else "", is_joined=is_joined))
        elif word == ")" and len(open_ones) > 1:
            closed = open_ones.pop()
            closed.is_joined |= [each[0] for each in words[place + 1 : place + 2]] == ["|"]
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
        function = function if function.function else _Bracket(names[first], is_joined="|" in names)
        first += 2
        if names[first : first + 1] and names[first][0] == "'" and names[first + 1 :][:1] == [","]:
            function.form = function.form or names[first][1:-1]  # The form for strftime.
            first += 2
    if first >= len(names) or not (names[first][0].isalpha() or names[first][0] in '"`[_'):
        return None
    return unquote(names[first]), function
