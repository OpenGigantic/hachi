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
_NUMBERS = ("a", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_SPAN = rf"(?P<count>{'|'.join(_NUMBERS)}|[0-9]{{1,2}})\s+(?P<unit>day|week)s?\b"
# How far away the task says that its date is, such as "in one week" and "7 days left".
_CLAIMS = (
    re.compile(rf"\b(?:in|exactly|only|just)\s+{_SPAN}", re.IGNORECASE),
    re.compile(
        rf"\b{_SPAN}\s+(?:\w+\s+)?"
        r"(?:before|prior|away|left|remain\w*|ahead|to go|until|from now)\b",
        re.IGNORECASE,
    ),
)
_USUAL = {1: "one day", 2: "two days", 3: "three days", 7: "one week", 14: "two weeks"}


def describe_distances(day: date, text: str) -> str:
    """Return how many days *day* is from each other date in *text*, or an empty text.

    A model that works out "one week before 1 March" is often wrong by some days. It and the user
    see that when they read the number of days (BB-853).
    """
    return " and ".join(
        f"{_count_days(other - day)} {'before' if other > day else 'after'} {other:%A, %Y-%m-%d}"
        for other in sorted(set(_find_dates(text, day)) - {day})
    )


def name_usual_dates(day: date, text: str) -> str:
    """Return the dates one day up to two weeks before each later date in *text*, to copy.

    A date is left out if *day* is already one of them.
    """
    later = sorted(other for other in set(_find_dates(text, day)) if other > day)
    return " ".join(
        f"For {other}, "
        + ", ".join(f"{name} before is {other - timedelta(days=n)}" for n, name in _USUAL.items())
        + "."
        for other in later
        if (other - day).days not in _USUAL
    )


def find_contradiction(day: date, text: str, today: date) -> str:
    """Return why *day* isn't as far from the date in *text* as the text says, or an empty text.

    Only one later date in the text is clear enough for that (BB-857). A text such as "in 3 days"
    may also count from *today*.
    """
    named = [other for other in set(_find_dates(text, day)) if other > day]
    claims = {_read_days(found) for form in _CLAIMS for found in form.finditer(text)}
    if len(named) != 1 or not claims or claims & {(named[0] - day).days, (day - today).days}:
        return ""
    right = " and ".join(
        f"{_count_days(timedelta(days=days))} before is {named[0] - timedelta(days=days)}"
        for days in sorted(claims)
    )
    return f"{day} is {_count_days(named[0] - day)} before {named[0]:%A, %Y-%m-%d}, but {right}."


def _read_days(claim: re.Match[str]) -> int:
    count = claim["count"].lower()
    number = int(count) if count.isdigit() else max(1, _NUMBERS.index(count))
    return number * (7 if claim["unit"].lower() == "week" else 1)


def _count_days(distance: timedelta) -> str:
    days = abs(distance.days)
    return f"{days} {'day' if days == 1 else 'days'}"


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
