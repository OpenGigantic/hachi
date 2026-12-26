"""Read numbers in a short form: ``39k``, ``$1.2M``, ``195rb``, and ``3 Mio. €``."""

from __future__ import annotations

import re
from functools import lru_cache

from hachi.tools._units import find_currency, find_unit, write_area

# How many zeros a word stands for. CR isn't there, because it mostly says that money came in.
_ZEROS = {
    zeros: words.split()
    for zeros, words in {
        3: "tsd тыс rb ribu 千 천",
        4: "万 만",
        5: "lakh lakhs lac",
        6: "mio mln млн mn jt juta tr triệu",
        7: "crore crores",
        8: "億 亿 억",
        9: "mrd mld bn млрд",
    }.items()
}
_WORDS = {word: zeros for zeros, words in _ZEROS.items() for word in words}
_LETTERS = {"k": 3, "K": 3, "T": 3, "M": 6}
_LISTED = "|".join(sorted(_WORDS, key=len, reverse=True))
# In 1.250k, the point can also divide the thousands, so nobody knows.
_SHORT = re.compile(
    r"(?P<before>[^0-9]*)(?P<whole>[0-9]{1,4})(?:[.,](?P<part>[0-9]{1,2}))?"
    rf"(?P<space>\s?)(?:(?P<word>(?i:{_LISTED}))|(?P<letter>[kKTM]))\.?(?P<after>[^0-9]*)"
)
_WITHOUT_CENTS = re.compile(r"(?<=[.,])[-\u2212\u2013]{1,2}(?=[^0-9]*$)")
_DIGITS_OF_SQLITE = 15  # That many are in the text that SQLite before 3.53 makes of a number.
_MOST_DECIMALS = 6  # Of a number that somebody wrote, and not calculated.
_WITHOUT_CENTS_AT_ALL = re.compile(r"(?<=[0-9])\s?(?:/-*|:-)$")  # In India and in Sweden.


@lru_cache(maxsize=1_000)  # Each cell comes here several times in a row.
def write_out(amount: str) -> str:
    """Return ``39000 km`` for ``39k km``, ``85 m²`` for ``85 m2``, and others as they are."""
    found = _SHORT.fullmatch(amount)
    if not found:
        return write_area(amount)
    word, letter, after = found["word"], found["letter"], found["after"]
    is_beside_money = bool(after) and find_currency(after.rstrip(".")) is not None
    # That is 39 km and 10 KR, and not 39 thousand of something.
    goes_on = after[:1].isalpha() and not is_beside_money
    if goes_on or find_unit((word or letter) + after):
        return amount
    if letter and not _is_short(found, is_beside_money=is_beside_money):
        return amount
    zeros = _WORDS[word.lower()] if word else _LETTERS[letter]
    digits = found["whole"] + (found["part"] or "").ljust(zeros, "0")
    return f"{found['before']}{digits}{after}"


def _is_short(found: re.Match[str], *, is_beside_money: bool) -> bool:
    """Return whether a letter stands for zeros. ``5 K`` is cold, and ``38M`` a size."""
    if is_beside_money:
        return True
    is_close = not found["space"]
    if found["letter"] in "kK":
        return is_close
    is_money = find_currency(found["before"].strip()) or find_currency(found["after"].strip())
    return found["letter"] == "M" and is_close and bool(is_money or found["part"])


def write_cents(cell: str) -> str:
    """Return ``1.200,00`` for ``1.200,-``, 1,200 for ``1,200/-``, and ``85 m²`` for ``85 m2``."""
    return _WITHOUT_CENTS_AT_ALL.sub("", _WITHOUT_CENTS.sub("00", write_out(cell)))


def shorten_fraction(number: float) -> float:
    """Return a number with an endless fraction, such as 1/3, as each SQLite writes it.

    A number that somebody wrote, such as a long ID, stays exact. Otherwise, two of them that
    differ only in the last digit would be the same.
    """
    if number == round(number, _MOST_DECIMALS):
        return number
    return float(f"{number:.{_DIGITS_OF_SQLITE}g}")
