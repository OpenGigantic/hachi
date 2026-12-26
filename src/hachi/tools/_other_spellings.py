"""Find texts that a question compares with cells in which they are written in another way.

For SQLite, ``Paris``, ``paris``, and ``PARIS`` are three cities. People type a file over months,
so it can have all of them, and a question that names one leaves out the others.
"""

from __future__ import annotations

import re
import unicodedata
from functools import cached_property, partial
from typing import TYPE_CHECKING

from hachi.tools._file_table import quote, show_name
from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._second_answer import IS_RANDOM, are_same, show_rows

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

    from hachi.tools._file_table import Column
    from hachi.tools._quoted_texts import QuotedText
    from hachi.tools._table_questions import Finding

_IS_ANOTHER = (
    "No cell of {name} is {text}, but there is {others}, and SQLite only finds the same letters. "
    "{advice}. If none of them is meant, keep {text} and write COLLATE BINARY behind it."
)
_ARE_MORE = (
    "{name} also has {others}, which SQLite doesn't count as {text}, and that changes the answer "
    "here. For all of them, {advice}. For {text} only, {only}."
)
_NEVER = "{function}(...) never gives {text}, because of its {letters} letters. Write {better}."
_IS_MIXED = (
    "Nothing here is {text}, because {function}(...) changes the letters of a part of it. Write "
    "{text} COLLATE NOCASE."
)
_NO_TEXT = "\1"  # Is at the end of no cell.
_LETTERS = {"lower": "capital", "upper": "small"}
_IS_EQUAL = re.compile(r"(?:(?P<is_not><>|!=|\bis\s+not)|==?|\bis)\s*$", re.IGNORECASE)
_IS_A_LIMIT = re.compile(r"[<>]=\s*$")
_IS_EXACT = re.compile(r"\s*collate\b", re.IGNORECASE)
_MOST_SHOWN = 6
_MANY_DIGITS = 7
_ENOUGH_DIGITS = 5  # Room 1-12 isn't room 112, but 114 55 is the postal code 11455.
_DASHES = re.compile(r"[\u2010-\u2015\u2212]")
_SEPARATOR, _MINUS = "\0", "\1"
_BETWEEN_DIGITS = re.compile(r"(?<=[0-9])[^\w+#*]+(?=[0-9])")
_BELOW_ZERO = re.compile(r"(?<!\w)-(?=[0-9])")
_HAVE_A_MEANING = frozenset("+#*-" + _SEPARATOR + _MINUS)  # In O+, O-, C#, and C++.
_INSIDE_A_CODE = re.compile(r"(?<=[0-9])(?:\s?[-\u2010-\u2015\u2212]\s?|\s)(?=[0-9])")
_HAS_NO_MEANING = re.compile(  # In Team #1, Germany*, and Köln-Bonn.
    r"^[+#*]+|#(?=[0-9])|(?<=[^\W\d_]{3})[*+]+$|(?<=[^\s(+#*\-])-(?=[^\s()+#*\-,;/])"
)
_WITH_ACCENTS = ("LATIN", "GREEK", "CYRILLIC", "ARABIC", "HEBREW")  # Others have vowels there.


def find_other_spellings(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if the file writes a text of the question in another way.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long this can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    texts = [each for each in read_quoted_texts(finding.sql) if _is_compared(each)]
    if not texts or IS_RANDOM.search(finding.sql):
        return ""
    limit()
    known: dict[str, _Cells] = {}
    for each in texts:
        if each.function in _LETTERS:
            find = _find_lost_name(db, each) if each.is_joined else _find_never(each)
            if find:
                return find
        columns = [
            (quote(table.name), column)
            for table in finding.used_tables
            for column in table.columns
            if column.name.lower() == each.name and _holds_texts(column)
        ]
        if (
            not columns
            or each.function
            or _IS_A_LIMIT.search(each.found.string[: each.found.start()])
        ):
            continue
        cells = known.get(each.name) or known.setdefault(each.name, _Cells(db, columns))
        if found := _find_others(db, finding.sql, each, cells):
            return found
    return ""


def _is_compared(each: QuotedText) -> bool:
    """Return whether a question looks for cells that are exactly this text."""
    sql, start, end = each.found.string, each.found.start(), each.found.end()
    is_equal = bool(_IS_EQUAL.search(sql[:start])) or each.after in ("=", "!")
    is_choice = each.inside == "in" or each.before == "when"
    return bool(each.text.strip()) and (is_equal or is_choice) and not _IS_EXACT.match(sql, end)


def _holds_texts(column: Column) -> bool:
    return not (column.is_number or column.is_date or column.is_code)


def _find_lost_name(db: sqlite3.Connection, each: QuotedText) -> str:
    """Return what to change in ``LOWER(first) || ' ' || LOWER(last) = 'Ann Lee'``.

    The text can be right if the question only changes a part of it, as in
    ``first || ' ' || LOWER(last) = 'Ann lee'``. So the question also runs with a text that is
    nowhere, and with the one that would be right.
    """
    sql, (start, end) = each.found.string, each.found.span()

    def _is_like(text: str, other: str) -> bool:
        asked = (show_rows(db.execute(sql[:start] + new + sql[end:])) for new in (text, other))
        return are_same(*asked, is_ordered=False)

    nowhere, mistake = _write(each.text + _NO_TEXT), _find_never(each)
    if not mistake or not _is_like(each.found[0], nowhere):
        return ""
    if not _is_like(_write(_change_letters(each)), nowhere):
        return mistake
    if not _is_like(f"{each.found[0]} COLLATE NOCASE", nowhere):
        return _IS_MIXED.format(text=each.found[0], function=each.function.upper())
    return ""


def _change_letters(each: QuotedText) -> str:
    return each.text.lower() if each.function == "lower" else each.text.upper()


def _find_never(each: QuotedText) -> str:
    """Return what to change in ``LOWER(city) = 'Paris'``, which is never true."""
    better = _change_letters(each)
    if better == each.text:
        return ""
    function, letters = each.function.upper(), _LETTERS[each.function]
    return _NEVER.format(
        function=function, text=_write(each.text), letters=letters, better=_write(better)
    )


class _Cells:
    """The texts in a column, or in several of the same name, each by its spelling."""

    def __init__(self, db: sqlite3.Connection, columns: list[tuple[str, Column]]) -> None:
        self.name = show_name(columns[0][1].name)
        self.texts = {
            str(cell)
            for table, column in columns
            for (cell,) in db.execute(f"SELECT DISTINCT {quote(column.name)} FROM {table}")  # noqa: S608 (quoted)
            if cell is not None
        }

    @cached_property
    def _by_letters(self) -> dict[str, list[str]]:
        return self._sort(_fold)

    @cached_property
    def _by_sound(self) -> dict[str, list[str]]:
        return self._sort(_fold_loosely)

    @cached_property
    def _by_digits(self) -> dict[str, list[str]]:
        return self._sort(lambda cell: _fold_loosely(_INSIDE_A_CODE.sub("", cell)))

    def _sort(self, fold: Callable[[str], str]) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for text in sorted(self.texts):
            found.setdefault(fold(text), []).append(text)
        return found

    def find_others(self, text: str) -> list[str]:
        """Return the other spellings of a text. If it isn't there itself, accents don't count."""
        if text in self.texts:
            return [other for other in self._by_letters[_fold(text)] if other != text]
        plain = _fold_loosely(text)
        return (self._by_sound.get(plain) or self._find_undivided(text)) if plain else []

    def _find_undivided(self, text: str) -> list[str]:
        """Return the same codes with spaces or hyphens, or without them if the text has some."""
        digits, whole = sum(map(str.isdigit, text)), _INSIDE_A_CODE.sub("", text)
        if digits + any(map(str.isalpha, text)) < _ENOUGH_DIGITS:
            return []
        others = self._by_digits.get(_fold_loosely(whole), [])
        return [each for each in others if text == whole or not _INSIDE_A_CODE.search(each)]


def _find_others(db: sqlite3.Connection, sql: str, each: QuotedText, cells: _Cells) -> str:
    """Return what to change if there are other spellings of a text that change the answer."""
    others, is_there = cells.find_others(each.text), each.text in cells.texts
    if not others or not _changes_the_answer(db, sql, each, others, is_there=is_there):
        return ""
    name, text = cells.name, _write(each.text)
    listed = ", ".join(map(_write, others))
    more = f", and {len(others) - _MOST_SHOWN} more" if len(others) > _MOST_SHOWN else ""
    shown = ", ".join(map(_write, others[:_MOST_SHOWN])) + more
    write = partial(_write_condition, name, _read_sign(sql, each))
    if is_there:
        advice, only = f"use {write([each.text, *others])}", f"use {write([each.text])}"
        if each.inside == "in":
            advice, only = f"add {listed} to the list", "write it there as " + text
        only += " COLLATE BINARY"
        return _ARE_MORE.format(name=name, text=text, others=shown, advice=advice, only=only)
    advice = f"Use {write(others)}"
    if each.inside == "in":
        advice = f"Write {listed} in the list in place of it"
    return _IS_ANOTHER.format(name=name, text=text, others=shown, advice=advice)


def _read_sign(sql: str, each: QuotedText) -> str:
    """Return how a question compares a text: with ``=``, ``<>``, or ``IS NOT``."""
    sign = _IS_EQUAL.search(sql[: each.found.start()])
    if sign and sign["is_not"]:
        return "IS NOT" if sign["is_not"][0] in "iI" else "<>"
    return "<>" if each.after == "!" else "="


def _write_condition(name: str, sign: str, texts: list[str]) -> str:
    """Return a condition for several texts that treats empty cells as the question does."""
    shown = [_write(text) for text in texts]
    if len(shown) == 1:
        return f"{name} {sign} {shown[0]}"
    if sign == "IS NOT":
        return f"({' AND '.join(f'{name} IS NOT {text}' for text in shown)})"
    return f"{name} {'IN' if sign == '=' else 'NOT IN'} ({', '.join(shown)})"


def _changes_the_answer(
    db: sqlite3.Connection, sql: str, each: QuotedText, others: list[str], *, is_there: bool
) -> bool:
    """Return whether the answer is another one with all spellings, or nobody can tell."""
    start, end = each.found.span()
    listed = ", ".join(map(_write, [each.text, *others]))
    if each.inside == "in":
        whole = sql[:start] + listed + sql[end:]
    elif sign := _IS_EQUAL.search(sql[:start]):
        word = "NOT IN" if sign["is_not"] else "IN"
        kept = " IS NOT 0" if _read_sign(sql, each) == "IS NOT" else ""  # The empty cells.
        whole = f"{sql[: sign.start()]} {word} ({listed}){kept}{sql[end:]}"
    elif is_there or len(others) > 1:
        return True
    else:
        whole = sql[:start] + _write(others[0]) + sql[end:]
    rows = show_rows(db.execute(sql)), show_rows(db.execute(whole))
    return not are_same(*rows, is_ordered="order by" in sql.lower())


def _fold(text: str) -> str:
    """Return a text without the difference between large and small letters, and more spaces."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _fold_loosely(text: str) -> str:
    """Return a text without accents, and without signs that don't change what it means.

    So ``Kredit-Karte`` is ``Kreditkarte``, but ``O-`` isn't ``O+``, and ``1.12`` isn't ``112``.
    All dashes are the same, and so are all separators in short numbers. In long numbers, such as
    those of phones, spaces and hyphens only help to read them.
    """
    letters = _DASHES.sub("-", unicodedata.normalize("NFKD", text.strip()).casefold())
    if sum(letter.isdigit() for letter in text) < _MANY_DIGITS:
        letters = _BETWEEN_DIGITS.sub(_SEPARATOR, letters)
    letters = "".join(_leave_out_accents(_BELOW_ZERO.sub(_MINUS, letters)).split())
    return "".join(
        letter
        for letter in _HAS_NO_MEANING.sub("", letters)
        if letter.isalnum() or letter in _HAVE_A_MEANING or _is_a_mark(letter)
    )


def _leave_out_accents(text: str) -> str:
    kept, base = [], "a"
    for letter in text:
        if not _is_a_mark(letter):
            base = letter if letter.isalnum() else base
        elif unicodedata.name(base, "").startswith(_WITH_ACCENTS):
            continue
        kept.append(letter)
    return "".join(kept)


def _is_a_mark(letter: str) -> bool:
    return unicodedata.category(letter).startswith("M")


def _write(text: str) -> str:
    doubled = text.replace("'", "''")
    return f"'{doubled}'"
