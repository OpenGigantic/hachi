"""Find columns whose texts differ in one number, such as ``Week 2`` and ``Week 10``.

People sort these by the number, and quarters such as ``Q4 2023`` by their year first. Letter by
letter, ``Week 10`` comes before ``Week 2``. Names such as ``DIN 7`` and ``12 Oak Ave`` look the
same, and nobody knows how to sort those, so they stay texts.
"""

from __future__ import annotations

import re

from hachi.tools._amounts import is_amount

_NUMBER = re.compile(r"[0-9]+")
_MOST_DIGITS = 15
_IS_BELOW_ZERO = re.compile(r"(?:^|[\s(])[-+\u2212]$")
_DECIMAL_SIGNS = frozenset({".", ","})
_SCORE = ("", "/", "")
_YEAR = r"(?P<year>(?:19|20)[0-9]{2}|(?<![0-9])[0-9]{2})"
_PART = (
    r"(?P<quarter>q|qtr|quarter|quartal)|(?P<half>h|half|hj|halbjahr)|"
    r"(?P<week>w|wk|week|kw|cw|woche)"
)
_PERIOD = re.compile(
    rf"(?:{_PART})\.?[-\s]?(?P<number>[0-9]{{1,2}})(?:\s*[-/,'\u2019]\s*|\s+){_YEAR}",
    re.IGNORECASE,
)
_NUMBER_FIRST = re.compile(
    rf"(?P<number>[0-9]{{1,2}})\.?\s?(?:{_PART})(?:\s*[-/,'\u2019]\s*|\s*){_YEAR}", re.IGNORECASE
)
_YEAR_FIRST = re.compile(
    rf"{_YEAR}[-/\s]*(?:{_PART})\.?[-\s]?(?P<number>[0-9]{{1,2}})", re.IGNORECASE
)
_FORMS = (_PERIOD, _NUMBER_FIRST, _YEAR_FIRST)
# What is counted one after the other.
_COUNTED = frozenset(
    {"day", "week", "wk", "cw", "month", "quarter", "year", "season", "round", "lap", "stage"}
    | {"step", "phase", "sprint", "level", "chapter", "lesson", "episode", "page", "q"}
    | {"tag", "woche", "kw", "monat", "quartal", "jahr", "saison", "runde", "etappe", "schritt"}
    | {"stufe", "kapitel", "lektion", "folge", "seite"}
)
_LAST_WORD = re.compile(r"([^\W\d_]+)[^\w#]*$")
_LAST = {"quarter": 4, "half": 2, "week": 53}  # The highest number of each part of a year.
_DIGITS_OF_A_YEAR = 4


def read_period(text: str) -> tuple[str, int, int] | None:
    """Return the kind, the year, and the number of a part of a year, or None for other texts.

    ``Q4 2023`` is the quarter 4 of 2023, and ``KW 10/2024`` the week 10 of 2024.
    """
    found = next(filter(None, (form.fullmatch(text) for form in _FORMS)), None)
    if not found:
        return None
    kind = next(name for name in _LAST if found[name])
    year, number = int(found["year"]), int(found["number"])
    is_short = len(found["year"]) < _DIGITS_OF_A_YEAR
    if not 0 < number <= _LAST[kind] or (is_short and kind == "week"):
        return None  # Nobody knows what W 10-24 is.
    return kind, year, number


class NumberedFinder:
    """Finds out whether the texts of a column are the same except for one number.

    Attributes:
        example: The first text with a number.
        words: How many texts have no number, such as ``Holiday``.
    """

    def __init__(self) -> None:
        self.example = ""
        self.words = 0
        self._count = 0
        self._has_others = False
        self._pieces: list[str] = []  # What is around the numbers.
        self._numbers: list[str] = []  # Those of the first text.
        self._different: set[int] = set()  # Which of them differ from text to text.
        self._kinds: set[str] = set()  # Which parts of a year the texts are.

    def add(self, cell: str) -> None:
        """Look at a cell, unless it is clear already."""
        if self._has_others:
            return
        numbers = _NUMBER.findall(cell)
        if not numbers:
            self.words += 1
            return
        self._count += 1
        period = read_period(cell)
        self._kinds.add(period[0] if period else "")
        pieces = _NUMBER.split(cell)
        if not self._pieces:
            self.example, self._pieces, self._numbers = cell, pieces, numbers
        if pieces == self._pieces:
            pairs = zip(numbers, self._numbers, strict=True)
            self._different |= {place for place, (one, other) in enumerate(pairs) if one != other}
        else:
            self._different |= {-1, len(numbers)}
        self._has_others = not self._is_a_period and not self._differs_in_one(cell, numbers)

    @property
    def _is_a_period(self) -> bool:
        return len(self._kinds) == 1 and "" not in self._kinds

    def _differs_in_one(self, cell: str, numbers: list[str]) -> bool:
        """Return whether a cell differs from the first one only in a number that can be sorted."""
        if len(self._different) > 1 or is_amount(cell):
            return False
        for place in self._different:
            before, behind = self._pieces[place], self._pieces[place + 1]
            if {before, behind} & _DECIMAL_SIGNS or _IS_BELOW_ZERO.search(before):
                return False
        if any(len(number) > _MOST_DIGITS for number in numbers):
            return False
        if tuple(self._pieces) == _SCORE:
            reached, highest = numbers
            is_plain = str(int(reached)) == reached and int(reached) <= int(highest)
            return is_plain and self._different <= {0}
        return "#" in cell or any(map(str.isalpha, cell))

    @property
    def _has_an_order(self) -> bool:
        return not self._has_others and bool(self._different)

    @property
    def _is_counted(self) -> bool:
        """Whether the number surely says which text comes first, as in ``Week 10``."""
        if self._is_a_period or tuple(self._pieces) == _SCORE:
            return True
        words = (_LAST_WORD.search(self._pieces[place]) for place in self._different)
        return all(word is not None and word[1].lower() in _COUNTED for word in words)

    @property
    def is_numbered(self) -> bool:
        """Whether each text has such a number, and the column is sorted by it."""
        return self._has_an_order and self._is_counted and not self.words

    def describe(self) -> str:
        """Return what to say about the order of such a column behind its name."""
        first = "year" if self._is_a_period else "number"
        order = f" (texts such as {self.example!r}, sorted by the {first})"
        return order if self.is_numbered else ""

    @property
    def can_be_numbered(self) -> bool:
        """Whether at least half of the texts have one, but the column stays a text.

        They can be names, or there are others without a number.
        """
        return self._has_an_order and not self.is_numbered and self.words <= self._count
