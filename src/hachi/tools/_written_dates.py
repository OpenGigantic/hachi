"""Dates that a question writes in another form, as in ``strftime('%d.%m.%Y', due) AS day``.

They are texts, and only a form that begins with the year has the order of the days.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from hachi.tools._select_items import WORD, unquote

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

_EARLIER, _LATER = datetime(2024, 12, 24, tzinfo=UTC), datetime(2025, 4, 2, tzinfo=UTC)
_IN_BRACKETS = r"(?:[^()]|\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\))*"
_CALL = re.compile(
    rf"\bstrftime\s*\(\s*'(?P<form>[^']*)'\s*,\s*(?P<value>{_IN_BRACKETS})\)", re.IGNORECASE
)
_NEW_NAME = re.compile(r"\s+(?:as\s+)?(\w+|\"[^\"]+\"|`[^`]+`|\[[^\]]+\])", re.IGNORECASE)
_TEXTS = re.compile(r"'(?:[^']|'')*'")
_A_YEAR = r"(?:19|20)[0-9]{2}"  # In 01.02.0030, there is none.
_PARTS = {  # What each letter in a form stands for: its place in the order, and its digits.
    **dict.fromkeys("YG", (0, r"[0-9]{4}")),
    **dict.fromkeys("yg", (0, r"[0-9]{2}")),
    **dict.fromkeys("VWU", (1, r"[0-9]{2}")),
    "m": (2, r"[0-9]{1,2}"),
    "j": (2, r"[0-9]{3}"),
    **dict.fromkeys("de", (3, r"\s?[0-9]{1,2}")),
    **dict.fromkeys("uw", (3, r"[0-9]")),
    **dict.fromkeys("pP", (4, r"[AaPp][Mm]")),
    **dict.fromkeys("HkIl", (5, r"\s?[0-9]{1,2}")),
    "M": (6, r"[0-9]{2}"),
    "S": (7, r"[0-9]{2}"),
    "f": (7, r"[0-9]{2}\.[0-9]{3}"),
}
_SHORT_FORMS = {"%F": "%Y-%m-%d", "%T": "%H:%M:%S", "%R": "%H:%M"}
_IN_ORDER = ("", "-", "-", "-", None, " ", ":", ":")  # What stands before each part.
_WITHOUT_NOON = {"I": "H", "l": "H", "k": "H", "e": "d"}
_SHORT_CALLS = {"%Y-%m-%d": "date({})", "%Y-%m-%d %H:%M:%S": "datetime({})"}
_NOON = {"I": "12", "l": "12"}  # Twelve is the first hour of each half of a day.
_MONTHS = 12


@dataclass(frozen=True, slots=True)
class DateForm:
    """A form of dates, such as ``%d.%m.%Y``.

    Attributes:
        form: The form.
        letters: The letters of its parts, or none if one isn't known.
        pattern: A pattern for a text in this form, also with more behind it.
        is_guessed: Whether the question puts the dates together. Then any sign can be between the
            parts.
    """

    form: str
    letters: str
    pattern: re.Pattern[str]
    is_guessed: bool = False

    @classmethod
    def read(cls, form: str, *, is_guessed: bool = False) -> DateForm:
        """Read a form of ``strftime``."""
        for short, whole in _SHORT_FORMS.items():
            form = form.replace(short, whole)
        letters, pattern = "", ""
        for part in re.findall(r"%.|[^%]+", form, re.DOTALL):
            if part[0] != "%":
                pattern += "[-./]" if is_guessed else re.escape(part)
            elif part[1] in _PARTS:
                letters += part[1]
                is_year = is_guessed and part[1] == "Y"
                pattern += f"({_A_YEAR if is_year else _PARTS[part[1]][1]})"
            else:
                return cls(form, "", re.compile("(?!)"))
        return cls(form, letters, re.compile(rf"{pattern}(?![./-]?[0-9])"), is_guessed)

    @property
    def is_out_of_order(self) -> bool:
        """Whether the letters of such dates have another order than the days."""
        places = [_PARTS[letter][0] for letter in self.letters]
        return places != sorted(places)

    @property
    def has_a_year(self) -> bool:
        return any(_PARTS[letter][0] == 0 for letter in self.letters)

    def find_order(self, text: str) -> tuple[tuple[str, ...], str] | None:
        """Return the parts of a date from the year on, and what is behind it, or None."""
        found = self.pattern.match(text)
        if not found:
            return None
        parts = {}
        for letter, part in zip(self.letters, found.groups(), strict=True):
            digits = part.strip().lower()
            parts[_PARTS[letter][0]] = ("0" if digits == _NOON.get(letter) else digits).zfill(4)
        return tuple(parts[place] for place in sorted(parts)), text[found.end() :]

    def can_be_meant(self, texts: Iterable[str]) -> bool:
        """Return whether none of the texts in this form has a month above 12."""
        found = (self.pattern.match(text) for text in texts)
        place = self.letters.index("m") + 1
        return all(int(each[place]) <= _MONTHS for each in found if each)

    def sort_parts(self) -> str:
        """Return a form with the same parts, from the year on, whose letters have their order."""
        letters = {_PARTS[letter][0]: _WITHOUT_NOON.get(letter, letter) for letter in self.letters}
        form = ""
        for place, letter in sorted(letters.items()):
            sign = _IN_ORDER[place]
            if sign is not None:
                form += f"{sign if form else ''}%{letter}"
        return form

    def show_examples(self) -> tuple[str, str]:
        """Return two days in this form, of which the first is earlier, but has later letters."""
        return _EARLIER.strftime(self.form), _LATER.strftime(self.form)


@dataclass(frozen=True, slots=True)
class WrittenDate:
    """A date in the form that a question gives it.

    Attributes:
        form: The form, such as ``%d.%m.%Y``.
        value: What is written in it, such as ``to_date(due)``.
        name: The new name in lower case, or empty.
        found: Where it is.
        order: What the form says about the order of the dates.
    """

    form: str
    value: str
    name: str
    found: re.Match[str]
    order: DateForm

    def is_meant_at(self, place: int, columns: Collection[str]) -> bool:
        """Return whether the name stands for the written date at a place in the question.

        Beside ``strftime('%d.%m.%Y', due) AS due``, a condition of the same ``SELECT`` is about the
        column. Outside of its brackets, it is about the new name.
        """
        if self.name not in columns:
            return True
        depth = 0
        for sign in _TEXTS.sub("", self.found.string[self.found.end() : place]):
            depth += (sign == "(") - (sign == ")")
            if depth < 0:
                return True
        return False


def write_in_order(value: str, form: str) -> tuple[str, str]:
    """Return a call that gives a date in a form, and what it gives for a day.

    Args:
        value: What the question makes a date of, such as ``to_date(due)``.
        form: A form whose letters have the order of the days.
    """
    call = _SHORT_CALLS.get(form, f"strftime('{form}', {{}})").format(value)
    return call, _LATER.strftime(form)


def read_written_dates(sql: str) -> list[WrittenDate]:
    """Return the dates to which a question gives a form."""
    dates = []
    for call in _CALL.finditer(sql):
        name = _NEW_NAME.match(sql, call.end())
        new_name = unquote(name[1]).lower() if name else ""
        form, value = call["form"], call["value"].strip()
        dates.append(WrittenDate(form, value, new_name, call, DateForm.read(form)))
    return dates


def find_select(sql: str, place: int) -> int:
    """Return where the brackets begin around the ``SELECT`` that a place belongs to, or 0."""
    words = [word for word in WORD.finditer(sql) if word.start() < place]
    selects = [0]
    for number, word in enumerate(words):
        if word[0] == "(":
            behind = words[number + 1][0].lower() if number + 1 < len(words) else ""
            selects.append(word.start() if behind in ("select", "with") else selects[-1])
        elif word[0] == ")" and len(selects) > 1:
            selects.pop()
    return selects[-1]
