"""Find the dates in a text, and tell how far another date is from them."""

from __future__ import annotations

import re
from contextlib import suppress
from datetime import date, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = (
    r"(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
)
_DAY = r"\b(?P<day>[0-9]{1,2})(?:st|nd|rd|th)?\b"
_YEAR = r"(?:,?\s+(?P<year>[0-9]{4})\b)?"
_FORMS = (
    re.compile(r"\b(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})(?![0-9])"),
    re.compile(rf"{_DAY}\s+(?:of\s+)?{_MONTH}{_YEAR}", re.IGNORECASE),
    re.compile(rf"\b{_MONTH}\s+{_DAY}{_YEAR}", re.IGNORECASE),
)


_USUAL = {1: "one day", 2: "two days", 3: "three days", 7: "one week", 14: "two weeks"}


def describe_distances(day: date, text: str) -> str:
    """Return how many days *day* is from each other date in *text*, or an empty text.

    A model that works out "one week before 1 March" is often wrong by some days. It sees that
    when it reads the number of days, and copies the right date from here (BB-853).
    """
    named = sorted(set(_find_dates(text, day)) - {day})
    return " ".join(_describe(day, other) for other in named)


def _describe(day: date, other: date) -> str:
    distance = (other - day).days
    count = f"{abs(distance)} {'day' if abs(distance) == 1 else 'days'}"
    side = "before" if distance > 0 else "after"
    described = f"This is {count} {side} {other:%A, %Y-%m-%d}."
    if distance < 0 or distance in _USUAL:
        return described
    dates = (f"{name} before is {other - timedelta(days=days)}" for days, name in _USUAL.items())
    return f"{described} For that date, {', '.join(dates)}."


def _find_dates(text: str, near: date) -> Iterator[date]:
    """Yield the dates in English or ISO form. One without a year is the one closest to *near*."""
    for form in _FORMS:
        for found in form.finditer(text):
            name = found["month"].lower()
            month = int(name) if name.isdigit() else _MONTHS.index(name[:3]) + 1
            years = [int(found["year"])] if found["year"] else range(near.year - 1, near.year + 2)
            dates = []
            for year in years:
                with suppress(ValueError):  # Such as 31 April.
                    dates.append(date(year, month, int(found["day"])))
            if dates:
                yield min(dates, key=lambda other: abs(other - near))
