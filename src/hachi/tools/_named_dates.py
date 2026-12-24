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
_YEAR = r"(?:,?\s+(?P<year>(?:19|20|21)[0-9]{2})\b)?"
_FORMS = (
    re.compile(r"\b(?P<year>(?:19|20|21)[0-9]{2})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})(?![0-9])"),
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
# How long before a date people mostly want to be reminded, by the number of days.
_USUAL = {
    1: "one day",
    2: "two days",
    3: "three days",
    7: "one week",
    14: "two weeks",
    21: "three weeks",
    28: "four weeks",
}
_LONGEST_MONTH = 31
_MONTH_BEFORE = re.compile(
    r"\b(?:a|one|1)\s+month\s+(?:\w+\s+)?(?:before|prior|ahead)\b", re.IGNORECASE
)
_SOON = 1  # Someone who says "tonight" or "tomorrow" doesn't count back from a date.


def describe_distances(day: date, text: str) -> str:
    """Return how many days *day* is from each other date in *text*, or an empty text."""
    return " and ".join(
        _describe(day, other) for other in sorted(set(_find_dates(text, day)) - {day})
    )


def find_doubt(day: date, text: str, today: date) -> str:
    """Return why *day* may be the wrong one for a reminder of the date in *text*, or nothing.

    A model that works out "one week before 1 March" is often wrong by some days, and tells the
    user that it is one week. It overlooks a remark, but it corrects a refused call (BB-853). Only
    a distance that people rarely ask for is a doubt. A number of days in the text, also from
    *today*, can explain it, but it never raises one: "twice a day until 9 January" says nothing
    about the reminder.
    """
    later = [other for other in set(_find_dates(text, day)) if other > day]
    if len(later) != 1:
        return ""  # Which of the dates it is about isn't clear.
    distance, from_today = (later[0] - day).days, (day - today).days
    claims = {_read_days(found) for form in _CLAIMS for found in form.finditer(text)}
    if _MONTH_BEFORE.search(text):
        claims.add(_count_month_before(later[0]))
    is_usual = distance in _USUAL or distance > _LONGEST_MONTH or from_today <= _SOON
    if is_usual or {distance, from_today} & claims:
        return ""
    others = [f"{name} before is {later[0] - timedelta(days=n)}" for n, name in _USUAL.items()]
    month = later[0] - timedelta(days=_count_month_before(later[0]))
    others.append(f"one month before is {month}")
    return (
        f"{day} is {_describe(day, later[0])}. For that date, {', '.join(others)}. Nothing was "
        "scheduled. If the user asked for one of these, use its date. If the user named the day "
        f'itself, write "{_count_days(later[0] - day)} before" in the task. Call this again.'
    )


def _describe(day: date, other: date) -> str:
    side = "before" if other > day else "after"
    return f"{_count_days(other - day)} {side} {other:%A, %Y-%m-%d}"


def _read_days(claim: re.Match[str]) -> int:
    count = claim["count"].lower()
    number = int(count) if count.isdigit() else max(1, _NUMBERS.index(count))
    return number * (7 if claim["unit"].lower() == "week" else 1)


def _count_month_before(day: date) -> int:
    """Return how many days before *day* the same day of the last month is, or its last day."""
    last = day.replace(day=1) - timedelta(days=1)
    return (day - last.replace(day=min(day.day, last.day))).days


def _count_days(distance: timedelta) -> str:
    days = abs(distance.days)
    return f"{days} {'day' if days == 1 else 'days'}"


def _find_dates(text: str, near: date) -> Iterator[date]:
    """Yield the dates in English or ISO form. One without a year is the one closest to *near*."""
    for form in _FORMS:
        for found in form.finditer(text):
            if found["month"] == "may" and not found["year"]:
                continue  # "Ask whether 12 may join."
            name = found["month"].lower()
            month = int(name) if name.isdigit() else _MONTHS.index(name[:3]) + 1
            years = [int(found["year"])] if found["year"] else range(near.year - 1, near.year + 2)
            dates = []
            for year in years:
                with suppress(ValueError):  # Such as 31 April.
                    dates.append(date(year, month, int(found["day"])))
            if dates:
                yield min(dates, key=lambda other: abs(other - near))
