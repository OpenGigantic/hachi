"""Find conditions about the text of an amount that don't mean what they say.

A model reads ``(300)``, ``-``, and ``5%`` in a file, and writes a question for those texts. In a
column of amounts, they are -300, an empty cell, and 5.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._file_table import show_name
from hachi.tools._parts_of_amounts import convert_clock, loses_gaps, seems_a_clock
from hachi.tools._units import are_of_one_kind, find_unit

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hachi.tools._amounts import AmountReader
    from hachi.tools._file_table import Column
    from hachi.tools._units import Unit

_TWO_MINUSES = (
    "to_number({name}) is already {number:.15g} for {cell!r}. Leave out the minus, or write "
    "ABS(to_number({name})) behind it."
)
_IS_EMPTY = "The cells of {name} with {text!r} are empty here. Use {name} IS NULL."
_IS_UNCLEAR = (
    "{name} holds texts such as {cell!r}, which are never equal to {number}. Use {advice}."
)
_IS_A_SHARE = "{cell!r} is {number:.15g} here, so write {percent:.15g} for {percent:.15g}%."

_IN_QUOTES = (
    "{function} gives a number, and SQLite puts every number below every text. Write the number "
    "without quotes, which is {number} for {text!r}."
)
_IS_LONG_IN_QUOTES = (
    "{function} gives a number, and SQLite puts every number below every text. Write {better} "
    "there, which is {number}."
)
_GIVES_A_NUMBER = (
    r"(?P<around_{0}>(?<!\w)(?:min|max)?\s*\(\s*)?"
    r"(?<!\w)(?P<{0}>to_number|sum|avg|total|count|abs|round|length)"
    r"\s*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)(?(around_{0})\s*\))"
)
# Also the second text in BETWEEN 0.5 AND '1:00', and each one in IN (0.75, '1:30').
_BEFORE_A_TEXT = (
    r"(?:[<>=!]+|(?:not\s+)?(?:in\s*\((?:[^()']*,)?"
    r"|between(?:\s+(?:[^\s'()]+|\w+\([^()]*\))\s+and)?))\s*"
)
_BESIDE_A_NUMBER = re.compile(
    rf"{_GIVES_A_NUMBER.format('first')}\s*{_BEFORE_A_TEXT}'(?P<behind>[^']*)'"
    rf"|'(?P<before>[^']*)'\s*[<>=!]+\s*{_GIVES_A_NUMBER.format('last')}",
    re.IGNORECASE,
)

_READS_A_COLUMN = re.compile(
    r"\bto_number\s*\(\s*([^(),]*[^(),\s])\s*(?:,\s*'(?P<unit>[^']*)')?", re.IGNORECASE
)
_CALCULATES = re.compile(r"[-+*/%]")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|`[^`]*`|\[[^\]]*\]")
_LONGEST_NUMBER = 15
# Behind it, each name in quotes is whole, so it isn't in one itself. The " in '5"' is no quote,
# and neither is the one in [Size (")].
_IS_OUTSIDE = (
    r"(?=(?:--[^\n]*|/\*(?:[^*]|\*(?!/))*\*/|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]"
    r"|[^\"])*+\Z)"
)
_CLOCK = re.compile(r"'(h:mm|m:ss)'\s*(?:,\s*'\w+'\s*)?\)")

_CASE = re.compile(r"\bcase\b(?:(?!\bcase\b|\bend\b).)*\bend\b", re.IGNORECASE | re.DOTALL)
_IIF = re.compile(
    r"\biif\s*\((?:[^()']|'[^']*'|\((?:[^()']|'[^']*'|\([^()]*\))*\))*\)", re.IGNORECASE
)
_SIDE = re.compile(r"'[^']*(?:\(|\)|\bdr\b|\bcr\b|[%_]dr|[%_]cr|-)[^']*'", re.IGNORECASE)
_NUMBER_OF = r"to_number\s*\(\s*(?P<{}>[^(),]*)\)"
_NEGATED = re.compile(
    rf"(?:-|-\s*1\s*\*)\s*\(?\s*{_NUMBER_OF.format('behind')}"
    rf"|{_NUMBER_OF.format('before')}\s*\*\s*\(?\s*-\s*1",
    re.IGNORECASE,
)
_CONDITION = re.compile(r"\bwhen\b.*?\bthen\b|\biif\s*\([^,]*", re.IGNORECASE | re.DOTALL)
_SIGNS = re.compile(
    r"(?:then|,)\s*-\s*1\s*(?:else|,)\s*1\b|(?:then|,)\s*1\s*(?:else|,)\s*-\s*1\b", re.IGNORECASE
)
_SUBTRACTS = re.compile(r"[0-9)]\s*-\s*(?:[0-9.]+\s*\*\s*)?(?:\w+\s*\(\s*)*$")
_FRACTION = r"(?P<{}>0?\.[0-9]*[1-9][0-9]*)(?![\w.])(?!\s*[-+*/])"
_COMPARES = r"(?:[<>]=?|==?|!=|\bbetween\b)"


def find_misleading_condition(sql: str, columns: Sequence[Column], reader: AmountReader) -> str:
    """Return what to change in a condition about the amounts, or an empty text.

    Args:
        sql: The question.
        columns: The columns of the tables that it reads.
        reader: What reads their amounts.
    """
    for column in columns:
        if column.writing.below_zero and _negates_twice(sql, column.name):
            cell = column.writing.below_zero
            number = reader.find_number(cell)
            if number is not None:
                return _TWO_MINUSES.format(name=show_name(column.name), number=number, cell=cell)
        if (text := _find_empty_text(sql, column)) is not None:
            return _IS_EMPTY.format(name=show_name(column.name), text=text)
        if number_beside := _find_number_beside(sql, column):
            return _IS_UNCLEAR.format(
                name=show_name(column.name),
                cell=column.writing.example,
                number=number_beside,
                advice=column.advise(),
            )
        cell = column.writing.smallest_share
        number = reader.find_number(cell) if cell else None
        if number is not None and abs(number) >= 1 and (fraction := _find_fraction(sql, column)):
            return _IS_A_SHARE.format(cell=cell, number=number, percent=round(fraction * 100, 9))
    return ""


def find_number_in_quotes(sql: str, columns: Sequence[Column], reader: AmountReader) -> str:
    """Return what to change if a question compares a number with one in quotes, or an empty text.

    Args:
        sql: The question.
        columns: The columns of the tables that it reads.
        reader: What reads the amounts in the files.
    """
    for found in _BESIDE_A_NUMBER.finditer(sql):
        text = found["before"] or found["behind"] or ""
        way = _CLOCK.search(found[0])
        number = convert_clock(text, way[1]) if way else None
        form = f", '{way[1]}'" if way else ""
        if number is None:
            wanted = None if _is_calculated(sql, found) else _find_unit_of_a_call(found[0], columns)
            own = reader.find_unit_of(text)
            number = reader.find_number(text)
            is_other = wanted and own and own != wanted and are_of_one_kind((wanted, own))
            if number is not None and wanted and own and is_other:
                number = float(f"{number * own.size / wanted.size:.14g}")
                form = f", '{wanted.name}'"
        if number is not None:
            function = found["first"] or found["last"]
            shown = f"{number:.15g}"
            if len(shown) < _LONGEST_NUMBER and not (":" in text and seems_a_clock(shown)):
                return _IN_QUOTES.format(function=function, number=shown, text=text)
            better = f"to_number('{text}'{form})"  # 9.66666666666667 isn't what 9:40 gives.
            return _IS_LONG_IN_QUOTES.format(function=function, better=better, number=shown)
    return ""


def _is_calculated(sql: str, found: re.Match[str]) -> bool:
    """Return whether a sign changes the number in a comparison, as in ``to_number(x) / 1000``."""
    beside = sql[: found.start()].rstrip()[-1:] + sql[found.end() :].lstrip()[:1]
    return bool(_CALCULATES.search(beside + _QUOTED.sub("", found[0])))


def _find_unit_of_a_call(call: str, columns: Sequence[Column]) -> Unit | None:
    """Return the unit of the numbers that a ``to_number`` gives, or None if nothing tells."""
    found = _READS_A_COLUMN.search(call)
    if not found:
        return None
    if wanted := find_unit(found["unit"] or ""):
        return wanted
    named = (column for column in columns if re.fullmatch(write_pattern(column.name), found[1]))
    return next((column.writing.only_unit for column in named), None)


def _negates_twice(sql: str, name: str) -> bool:
    """Return whether a question turns around the sign of the payments, and only of those."""
    pattern = write_pattern(name)
    number = re.compile(rf"to_number\s*\(\s*{pattern}", re.IGNORECASE)
    kept = re.compile(rf"(?:\bthen|\belse|,)\s*\(?\s*{number.pattern}", re.IGNORECASE)
    for found in (*_CASE.finditer(sql), *_IIF.finditer(sql)):
        asked = " ".join(_CONDITION.findall(found[0]))
        if not (_SIDE.search(asked) and re.search(pattern, asked)):
            continue
        negated = [each["behind"] or each["before"] for each in _NEGATED.finditer(found[0])]
        is_meant = any(re.fullmatch(pattern, each.strip()) for each in negated)
        if is_meant and kept.search(_NEGATED.sub("", found[0])):
            return True
        if _SUBTRACTS.search(sql[: found.start()]) and kept.search(found[0]):
            return True
        if _SIGNS.search(found[0]) and number.search(sql):
            return True
    return False


def _find_empty_text(sql: str, column: Column) -> str | None:
    """Return the text of an empty cell that a question looks for."""
    gaps = column.gaps if loses_gaps(column) else column.gaps & {""}  # In a name, n/a is a text.
    if not gaps or _asks_for_null(sql, column.name):
        return None
    texts = _find_texts_beside(sql, column.name)
    texts += re.findall(
        rf"\blength\s*\((?:\s*trim\s*\()?\s*{write_pattern(column.name)}[\s)]*(?:=|==|<=)\s*0()\b",
        sql,
        re.IGNORECASE,
    )
    return next((text for text in texts if text.strip().lower() in gaps), None)


def _find_number_beside(sql: str, column: Column) -> str:
    """Return a number that no cell of a column is, because each one can be read in two ways."""
    writing = column.writing
    is_always_unclear = writing.with_point + writing.with_comma == column.values > 0
    if column.decimal or column.is_number or not is_always_unclear:
        return ""
    name, number = write_pattern(column.name), r"([0-9]+(?:\.[0-9]+)?)(?![\w.])"
    behind = rf"{name}\s*(?:==?|<>|!=|(?:not\s+)?in\s*\()\s*{number}"
    found = re.search(rf"{behind}|(?<![\w.]){number}\s*(?:==?|<>|!=)\s*{name}", sql, re.IGNORECASE)
    return (found[1] or found[2]) if found else ""


def _asks_for_null(sql: str, name: str) -> bool:
    return bool(re.search(rf"{write_pattern(name)}\s+is\s+null\b", sql, re.IGNORECASE))


def _find_texts_beside(sql: str, name: str) -> list[str]:
    """Return the texts of which a question asks whether a column has them."""
    column = rf"(?:\b(?:trim|lower|upper)\s*\(\s*)*{write_pattern(name)}[\s)]*"
    is_one = r"(?:==?|\bis\s+not\b|\bis\b|\blike\b|\bglob\b)"
    texts = re.findall(rf"{column}{is_one}\s*'([^']*)'", sql, re.IGNORECASE)
    for listed in re.findall(rf"{column}(?<!\bnot )\bin\s*\(([^()]*)\)", sql, re.IGNORECASE):
        texts += re.findall("'([^']*)'", listed)
    texts += re.findall(rf"'([^']*)'\s*==?\s*{column}", sql, re.IGNORECASE)
    return texts + re.findall(rf"\bcase\s+{column}when\s*'([^']*)'", sql, re.IGNORECASE)


def asks_for_words(sql: str, name: str) -> bool:
    """Return whether a question sees to the cells of a column that have a word or nothing.

    Args:
        sql: The question.
        name: The column.
    """
    texts = _find_texts_beside(sql, name)
    if any(not any(map(str.isdigit, text)) for text in texts):
        return True
    column = write_pattern(name)
    sees_to_them = (
        rf"{column}\s+(?:is\s+(?:not\s+)?|not)null\b|\bcount\s*\(\s*(?:distinct\s+)?{column}"
    )
    # M is the same size as M, but a missing number is the same as nothing. A 38 is no word.
    is_a_number = r"(?!\s*\(?\s*[-+]?\.?[0-9])"
    is_equal = rf"{column}\s*(?:==?|<>|!=|(?:not\s+)?in\b){is_a_number}"
    is_equal += rf"|(?:[^<>\s]\s*=|<>|!=)\s*{column}"
    is_among = r"\b(?:natural|using|union|except|intersect|distinct)\b"
    replaces_them = rf"\b(?:coalesce|ifnull)\s*\(\s*{column}\s*,\s*'"
    ways = rf"{sees_to_them}|{is_equal}|{is_among}|{replaces_them}"
    return bool(re.search(ways, sql, re.IGNORECASE))


def _find_fraction(sql: str, column: Column) -> float:
    """Return the number between 0 and 1 that a question compares a column with, or 0."""
    name = write_pattern(column.name)
    behind = rf"{name}\s*\)?\s*{_COMPARES}\s*{_FRACTION.format('behind')}"
    before = rf"(?<![\w.]){_FRACTION.format('before')}\s*{_COMPARES}\s*(?:to_number\s*\(\s*)?{name}"
    found = re.search(rf"{behind}|{before}", sql, re.IGNORECASE)
    return float(found["behind"] or found["before"]) if found else 0


def write_pattern(name: str) -> str:
    """Return a pattern for a column, also in quotes or behind the name of its table.

    The column ``Unit`` isn't in ``"Unit Price"``.

    Args:
        name: The column.
    """
    names = "|".join(map(re.escape, dict.fromkeys((name, name.replace('"', '""')))))
    names = f"(?i:{names})"
    in_quotes = rf"\"{names}\"|`{names}`|\[{names}\]"
    alone = rf"(?<![\"`\[]){names}(?![\w$\"`\]]){_IS_OUTSIDE}"
    return rf"(?:\w+\s*\.\s*)?(?<![\w$])(?:{in_quotes}|{alone})(?!\s*\()"
