"""Read a date in the ways that people and programs write it: ``28.02.2026``, ``28 févr. 2026``."""

from __future__ import annotations

import re
from contextlib import suppress
from datetime import date
from functools import lru_cache
from typing import Literal, NamedTuple
from unicodedata import category, digit, normalize

DAY_FIRST: Literal["DMY"] = "DMY"
MONTH_FIRST: Literal["MDY"] = "MDY"
Order = Literal["DMY", "MDY"]

MOST_CHARS = 80  # Sat Feb 28 2026 14:30:00 GMT+0530 (India Standard Time)
_SHORTEST = 3  # Letters of a month: "mar" is March in all of these languages, "ma" is nothing.
# English, German, French, Spanish, Portuguese, Italian, Dutch, Danish, Norwegian, Swedish, Polish,
# Czech, Hungarian, and Turkish, without their accents.
_MONTH_NAMES = (
    "january januar janner janvier enero janeiro gennaio januari styczen stycznia leden ledna ocak",
    "february februar fevrier febrero fevereiro febbraio februari luty lutego unor unora subat",
    "march marz mars marzo marco maart mrz mrt marts marzec marca brezen brezna marcius mart",
    "april avril abril aprile kwiecien kwietnia duben dubna aprilis nisan",
    "may mai mayo maio maggio mei maj maja kveten kvetna majus mayis",
    "june juni juin junio junho giugno czerwiec czerwca cerven cervna junius haziran",
    "july juli juillet julio julho luglio lipiec lipca cervenec cervence julius temmuz",
    "august aout agosto augustus augusti sierpien sierpnia srpen srpna augusztus agustos",
    "september septembre septiembre setembro settembre setiembre wrzesien wrzesnia zari szeptember "
    "eylul",
    "october oktober octobre octubre outubro ottobre pazdziernik pazdziernika rijen rijna ekim",
    "november novembre noviembre novembro listopad listopada listopadu kasim",
    "december dezember decembre diciembre dezembro dicembre grudzien grudnia prosinec prosince "
    "aralik",
)
# With the words that can be there instead, such as "le 28 mars".
_BEFORE_A_DATE = (
    "monday tuesday wednesday thursday friday saturday sunday mon tue tues wed thu thur thurs fri "
    "sat sun montag dienstag mittwoch donnerstag freitag samstag sonnabend sonntag mo di mi do fr "
    "sa so lundi mardi mercredi jeudi vendredi samedi dimanche lun mar mer jeu ven sam dim lunes "
    "martes miercoles jueves viernes sabado domingo mie jue vie sab dom segunda terca quarta "
    "quinta sexta seg ter qua qui sex lunedi martedi mercoledi giovedi venerdi sabato domenica gio "
    "maandag dinsdag woensdag donderdag vrijdag zaterdag zondag ma wo vr za zo mandag tirsdag "
    "onsdag torsdag fredag lordag sondag tisdag man tir ons tor fre lor son tis pon wt sr czw pt "
    "sob nd po ut st ct pa ne am den le el il dnia"
)
_WEEKDAYS = frozenset(_BEFORE_A_DATE.split())
_ZONES = {"z": 0, "utc": 0, "gmt": 0, "est": -300, "edt": -240, "cst": -360, "cdt": -300}
_ZONES |= {"mst": -420, "mdt": -360, "pst": -480, "pdt": -420, "bst": 60, "cet": 60, "cest": 120}
_ZONES |= {"ist": 330, "jst": 540}  # In minutes, as each of them is most often meant.
_WEEKDAY = r"(?:(?P<weekday>[a-z]{2,10})(?:-feira)?\.?,?\s+)?"
_MONTH = r"(?P<month>[a-z]{3,12})\.?"
_CLOCK = (
    r"(?P<hour>[0-9]{1,2})(?:(?P<full>\s?(?:h|uhr|uur))|(?:[:.]|\s?[hu]\s?)(?P<minute>[0-5][0-9])"
    r"(?:[:.](?P<second>[0-5][0-9])(?:[.,](?P<fraction>[0-9]{1,9}))?)?)?"
    r"(?:\s?(?P<half>[ap])(?:\.?\s?m)?\.?)?(?:\s?(?:uhr|uur|hrs?|hs?))?"
)
_ZONE = (
    rf"(?:\s?(?P<zone>{'|'.join(_ZONES)})?(?P<offset>[+-][0-9]{{2}}(?::?[0-9]{{2}})?)?)"
    r"(?:\s(?:[a-z]{3,4}|\([^()]*\)))?"
)
_TIME = (
    r"(?:(?:,?\s+(?:(?:at|um|om|a|as|alle|a las|ore|o|v|kl|klo|godz|saat)\.?\s+)?|T|:)"
    rf"{_CLOCK}{_ZONE})?"
)
_WHOLE_YEAR = r"(?P<year>(?:1[0-9]|2[01])[0-9]{2})"
_YEAR = r"(?P<year>(?:1[0-9]|2[01])[0-9]{2}|'?[0-9]{2})(?:\.|\s?r\.)?"
_TH = r"(?:st|nd|rd|th|er|\.|[º°])?"
_OF = r"(?:(?:of|de|do)\s+)?"
_FORMS = tuple(
    re.compile(form, re.IGNORECASE)
    for form in (
        # 26-02-28 is no date here, because the year can be the first part of it.
        rf"{_WEEKDAY}(?P<one>[0-9]{{1,2}})\s?(?P<sign>[./-])\s?(?P<two>[0-9]{{1,2}})\s?(?P=sign)"
        rf"(?:\s(?=[0-9]{{4}}))?(?<!-(?=[0-9]{{2}}(?![0-9]))){_YEAR}{_TIME}",
        # In Sweden and Denmark, the day is first here.
        rf"{_WEEKDAY}(?P<one>[0-9]{{1,2}})/(?P<two>[0-9]{{1,2}})[\s-]{_WHOLE_YEAR}{_TIME}",
        rf"{_WHOLE_YEAR}([./:-])\s?(?P<two>[0-9]{{1,2}})\2\s?(?P<one>[0-9]{{1,2}})\.?{_TIME}",
        rf"{_WEEKDAY}(?P<one>[0-9]{{1,2}}){_TH}[\s/-]*{_OF}{_MONTH},?[\s/-]*{_OF}{_YEAR}{_TIME}",
        rf"{_WEEKDAY}{_MONTH}[\s/-]*(?P<one>[0-9]{{1,2}}){_TH},?[\s/-]+{_YEAR}{_TIME}",
        rf"{_WEEKDAY}{_MONTH}\s+(?P<one>[0-9]{{1,2}})\s+{_CLOCK}(?:\s[a-z]{{3,4}})?\s+{_WHOLE_YEAR}"
        rf"{_ZONE}",
        rf"{_WHOLE_YEAR}\.?[\s/-]+{_MONTH}[\s/-]+(?P<one>[0-9]{{1,2}})\.?{_TIME}",
        rf"{_WHOLE_YEAR}\s?[年년]\s?(?P<two>[0-9]{{1,2}})\s?[月월]\s?(?P<one>[0-9]{{1,2}})\s?[日일]"
        rf"(?:\s?\([^()]\))?{_TIME}",
        r"(?P<year>(?:19|20)[0-9]{2})(?P<two>[01][0-9])(?P<one>[0-3][0-9])T(?P<hour>[0-9]{2})"
        r"(?P<minute>[0-5][0-9])(?P<second>[0-5][0-9])?(?P<zone>Z)?(?P<offset>[+-][0-9]{4})?",
        # A month alone is its first day, which SQLite can sort and take apart.
        rf"{_MONTH}[\s/-]*{_OF}{_WHOLE_YEAR}",
        rf"{_MONTH}(?:-|\s?')(?P<year>[0-9]{{2}})",
        r"(?P<two>0?[1-9]|1[0-2])/(?P<year>(?:19|20)[0-9]{2})",
        r"(?P<year>(?:19|20)[0-9]{2})-(?P<two>0[1-9]|1[0-2])",
        rf"{_WHOLE_YEAR}\s?[年년]\s?(?P<two>[0-9]{{1,2}})\s?[月월]",
    )
)
_FIRST_OF_THE_1900S = 69
_NOON = 12


def _list_months() -> dict[str, int]:
    """Return the month for each beginning of a name that stands for one month only."""
    found: dict[str, set[int]] = {}
    for number, names in enumerate(_MONTH_NAMES, 1):
        for name in names.split():
            for length in range(_SHORTEST, len(name) + 1):
                found.setdefault(name[:length], set()).add(number)
    whole = {name: n for n, names in enumerate(_MONTH_NAMES, 1) for name in names.split()}
    return {name: min(months) for name, months in found.items() if len(months) == 1} | whole


_MONTHS = _list_months()


def find_month(name: str) -> int:
    """Return the number of a month for its name, such as ``Mar`` and ``März``, or 0."""
    return _MONTHS.get(_simplify(name).lower(), 0)


class Reading(NamedTuple):
    """The two ways to read a date. One of them is empty if there is no such day.

    Attributes:
        day_first: The date if the day comes first, as ``2026-02-28`` or ``2026-02-28 14:30``.
        month_first: The date if the month comes first.
        has_points: Whether it is like ``3.4.2026``. Then the day is first, if nothing tells.
        can_be_a_version: Whether it is like ``3.4.26``, but not like ``03.04.26``.
        offset: How far its time is from UTC, as ``+05:30``, or empty if it doesn't say so.
    """

    day_first: str
    month_first: str
    has_points: bool = False
    can_be_a_version: bool = False
    offset: str = ""

    @property
    def is_open(self) -> bool:
        """Whether it can be two different days."""
        return bool(self.day_first and self.month_first) and self.day_first != self.month_first

    def choose(self, order: Order) -> str:
        """Return the date by the order in its column, or the only one that there is."""
        first, other = self.day_first, self.month_first
        return (other or first) if order == MONTH_FIRST else (first or other)


@lru_cache(maxsize=20_000)
def read_date(cell: str) -> Reading | None:
    """Return the date in a cell, or None if it holds something else, or more than a date."""
    if len(cell) > MOST_CHARS or not any(map(str.isdigit, cell)):
        return None
    text = (cell if cell.isascii() else _simplify(cell)).strip("[]")
    for found in filter(None, (form.fullmatch(text) for form in _FORMS)):
        parts = found.groupdict()
        time = _read_time(parts)
        is_day = (parts.get("weekday") or "mo").lower() in _WEEKDAYS
        reading = _read_day(parts, time) if is_day and time is not None else None
        if reading and any(reading[:2]):
            return reading
    return None


def _simplify(text: str) -> str:
    """Return a text with ``fevr`` for ``févr``, and with the digits 0 to 9 for others."""
    letters = (str(digit(each, each)) for each in normalize("NFD", text) if category(each) != "Mn")
    return normalize("NFC", "".join(letters))


def _read_day(parts: dict[str, str | None], time: str) -> Reading | None:
    """Return both ways to read a date with its *time*, each empty if there is no such day."""
    written = (parts["year"] or "").lstrip("'")
    year = int(written)
    has_whole_year = len(written) > len("26")
    if not has_whole_year:
        year += 1900 if year >= _FIRST_OF_THE_1900S else 2000
    first, second = parts.get("one") or "1", parts.get("two") or "0"
    offset = _read_offset(parts)
    if month := parts.get("month"):
        day = _write(year, _MONTHS.get(month.lower(), 0), int(first), time)
        return Reading(day, day, offset=offset)
    one, two = int(first), int(second)
    day_first = _write(year, two, one, time)
    if "sign" not in parts:
        return Reading(day_first, day_first, offset=offset)
    has_points = parts["sign"] == "."
    is_padded = has_whole_year or "0" in (first[0], second[0])
    month_first = _write(year, one, two, time)
    return Reading(day_first, month_first, has_points, has_points and not is_padded, offset)


def _read_time(parts: dict[str, str | None]) -> str | None:
    """Return `` 14:30`` for the time in a date, an empty text without one, or None."""
    if not (written := parts.get("hour")):
        return ""
    hour, minute, half = int(written), parts["minute"], parts.get("half")
    if half:
        if not 0 < hour <= _NOON:
            return None
        hour = hour % _NOON + (_NOON if half in "pP" else 0)
    if hour >= 2 * _NOON or not (minute or half or parts.get("full")):
        return None
    second = f":{parts['second']}" if parts["second"] else ""
    fraction = f".{parts['fraction']}" if parts.get("fraction") else ""
    return f" {hour:02d}:{minute or '00'}{second}{fraction}"


def _read_offset(parts: dict[str, str | None]) -> str:
    """Return ``+05:30`` for a zone such as ``+0530`` or ``IST``, or an empty text."""
    if offset := parts.get("offset"):
        digits = offset[1:].replace(":", "").ljust(4, "0")
        return f"{offset[0]}{digits[:2]}:{digits[2:]}"
    if not (zone := parts.get("zone")):
        return ""
    minutes = _ZONES[zone.lower()]
    return f"{'-' if minutes < 0 else '+'}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def _write(year: int, month: int, day: int, time: str = "") -> str:
    with suppress(ValueError):
        return f"{date(year, month, day).isoformat()}{time}"
    return ""
