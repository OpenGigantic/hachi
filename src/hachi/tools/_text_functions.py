"""The functions for texts that a question can use.

SQLite's own ``LOWER``, ``UPPER``, ``LIKE``, and ``NOCASE`` only know the letters from A to Z, so
``LOWER(city) = 'köln'`` misses ``KÖLN``. For files with other letters, these take their place.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3

    Value = str | bytes | int | float | None

_A_WORD = 3  # Letters.
_DOTTED_I = "i\u0307"  # What Python makes of the capital in İzmir. People write izmir.


def add_text_functions(db: sqlite3.Connection, *, is_ascii: bool) -> None:
    """Give a database ``split_part``, and functions that know all letters if they are needed.

    Args:
        db: The database.
        is_ascii: Whether the files and the question only have the letters from A to Z. Then
            SQLite's own functions do, which are faster.
    """
    db.create_function("split_part", 3, _split_part, deterministic=True)
    if is_ascii:
        return
    db.create_function("lower", 1, _write_small, deterministic=True)
    db.create_function("upper", 1, _write_large, deterministic=True)
    db.create_function("like", 2, _is_like, deterministic=True)
    db.create_function("like", 3, _is_like, deterministic=True)
    db.create_collation("NOCASE", _compare_letters)


def _split_part(text: object, separator: object, number: object) -> str | None:
    """Return the part with a *number* from 1 on, or from the end if negative."""
    if text is None or not separator:
        return None
    parts = str(text).split(str(separator))
    place = int(str(number))
    index = place - 1 if place > 0 else len(parts) + place
    return parts[index] if place and 0 <= index < len(parts) else ""


def write_small(text: str) -> str:
    """Return what ``LOWER`` gives for a text."""
    return text.lower().replace(_DOTTED_I, "i")


def _write_small(value: Value) -> str | None:
    return None if value is None else write_small(str(value))


def _write_large(value: Value) -> str | None:
    return None if value is None else str(value).upper()


def _compare_letters(first: str, second: str) -> int:
    one, other = first.lower(), second.lower()
    return (one > other) - (one < other)


def _is_like(pattern: Value, value: Value, escape: Value = None) -> bool | None:
    """Return whether ``value LIKE pattern``, for which SQLite calls this function."""
    if pattern is None or value is None:
        return None
    text = str(value)
    wanted, small = write_small(str(pattern)), write_small(text)
    if "\u00df" in wanted and text == text.upper() and _has_a_word(wanted):
        # In capitals, Straße is STRASSE or STRAẞE.
        wanted, small = wanted.replace("\u00df", "ss"), small.replace("\u00df", "ss")
    like = _read_pattern(_write_one_sigma(wanted), str(escape or ""))
    return bool(like.fullmatch(_write_one_sigma(small)))


def _has_a_word(pattern: str) -> bool:
    """Return whether a pattern has more than a letter or two, as ``%ß%`` is about that letter."""
    return any(sum(map(str.isalpha, part)) >= _A_WORD for part in pattern.split("%"))


def _write_one_sigma(text: str) -> str:
    """Return a text with the same small sigma everywhere, as a pattern can end in a word."""
    return text.replace("\u03c2", "\u03c3")


@lru_cache(maxsize=256)
def _read_pattern(pattern: str, escape: str) -> re.Pattern[str]:
    """Return a pattern of ``LIKE`` as a regular expression that never tries a part twice."""
    parts, text = [""], iter(pattern)
    for sign in text:
        if escape and sign == escape.lower():
            parts[-1] += re.escape(next(text, ""))
        elif sign == "%":
            parts.append("")
        else:
            parts[-1] += "." if sign == "_" else re.escape(sign)
    first, *others = parts
    if not others:
        return re.compile(first, re.DOTALL)
    *between, last = others
    found = "".join(f"(?>.*?{part})" for part in between if part)
    return re.compile(f"{first}{found}.*{last}", re.DOTALL)
