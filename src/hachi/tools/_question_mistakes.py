"""Find the mistakes in a question that make its answer certainly wrong."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._amount_conditions import (
    find_misleading_condition,
    find_number_in_quotes,
    write_pattern,
)
from hachi.tools._amount_questions import find_wrong_amounts
from hachi.tools._column_uses import find_meanings
from hachi.tools._date_calculations import find_date_in_a_calculation
from hachi.tools._file_table import quote, show_name
from hachi.tools._line_questions import find_split_table
from hachi.tools._parts_of_amounts import find_cut_clock
from hachi.tools._places import Look, find_places
from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._second_answer import are_same, show_rows
from hachi.tools._select_items import WORD, read_new_names
from hachi.tools._sorted_places import find_sorted_places
from hachi.tools._truth_values import find_truth_value
from hachi.tools._unit_sums import find_mixed_sum

if TYPE_CHECKING:
    import sqlite3

    from hachi.tools._quoted_texts import QuotedText
    from hachi.tools._table_questions import Finding

LINES = "lines"
ASK_FOR_LESS = (
    "Ask for less at once. For a join or an inner SELECT that compares calculated values, "
    "calculate them first, as in WITH a AS MATERIALIZED (SELECT id, to_number(price) AS p FROM "
    "data) SELECT ... JOIN ... ON a.p = b.p."
)
_MIXED_KINDS = (
    "{column} has numbers in one SELECT and texts in another, and 101 is never the same as '101'. "
    "Use {conversion} for this column in each SELECT."
)
_PART_IS_TEXT = (
    "{function} gives a text, and a text is never the same as a number. Compare "
    "CAST({function}(...) AS INTEGER) instead, or AS REAL for decimals."
)
_NO_TYPE = (
    "SQLite has no type for dates, so CAST(... AS {kind}) gives only the number in front, such as "
    "2026. Use {better} instead."
)
_NO_MODIFIER = (
    "{text!r} isn't a modifier that {function}(...) knows, so it gives no value for any date. "
    "Leave it out. For another form of the date, use strftime('%d.%m.%Y', ...)."
)
_OTHER_NAME = (
    "unit_of(...) gives {name!r} for these amounts, so {text!r} is none of its values. Write "
    "{name!r} there."
)
_NOT_IN_QUOTES = (
    "{name} has codes such as {code!r}, and for SQLite, {number} without quotes is a number, in "
    "which 1.1 and 1.10 are the same. Write it as a text: '{number}'."
)
_IS_NO_NUMBER = (
    "{name} has codes, and as a number, 3.10 is 3.1, which is below 3.9. {name} alone is sorted "
    "and compared by its parts. If its cells are numbers, use to_number({name})."
)
_HAS_A_COLON = (
    "The times in {name} have a colon in this table, such as '07:30' for 07.30, so {text!r} isn't "
    "in them. Write ':' there, or use to_number({name}) for the hours, which is 7.5 for it."
)
_LOSES_A_ZERO = (
    "{name} has numbers, and the text of {number} is '{short}', so {text!r} misses it. "
    "Write printf('%.2f', {name}) in place of {name} there."
)
_BEGINS_WITH_THE_HOUR = re.compile(r"([0-9]+)\.[%*]")
_ENDS_WITH_A_ZERO = re.compile(r"[%*]?([0-9]*)\.([0-9])0")
_TAKES_MODIFIERS = frozenset({"date", "time", "datetime", "julianday", "unixepoch"})
_IN_PLACE_OF_A_CAST = {"DATE": "date(to_date(...))", "TIME": "time(to_date(...))"}
_OR_IN_BRACKETS = re.compile(r"\)\s*or\s*\(")
_BEGINS_ANOTHER_PART = frozenset({"select", "from", "where", "having", "union", "except"})
_NUMBER = r"([0-9]+\.[0-9]+)(?![\w.])"
_BESIDE_A_NUMBER = (
    rf"{{name}}\s*(?:[<>=!]+|between|(?:not\s+)?in\s*\((?:[^()]*,)?)\s*{_NUMBER}"
    rf"|\bcase\s+{{name}}\s+(?:(?!\bend\b).)*?\bwhen\s+{_NUMBER}"
    rf"|{_NUMBER}\s*[<>=!]+\s*{{name}}"
)
_AS_A_NUMBER = r"\bcast\s*\(\s*{name}\s+as\s+(?:real|float|double|decimal|numeric)[^()]*\)"
_NOT_NAMES = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", re.DOTALL)
_PART = (
    r"\b(split_part|substr|substring|strftime|to_date|date|time|datetime|l?trim|rtrim|replace|lower|upper)"
    r"\s*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)\s*"
)
_COMPARES_A_PART = re.compile(
    rf"(?<![-+*/%])(?<![-+*/%] ){_PART}(?:[<>=!]+|(?:not\s+)?(?:in\s*\(|between))\s*[-+]?[0-9]"
    rf"|(?<![\w.])[0-9]+(?:\.[0-9]+)?\s*[<>=!]+\s*{_PART}(?!\s*[-+*/%])"
    rf"|(?<![-+*/%])(?<![-+*/%] ){_PART}[<>=!]+\s*{_PART}[-+*/%]"
    rf"|\bcase\s+{_PART}when\s*[-+]?[0-9]",
    re.IGNORECASE,
)


_CAST_TO_A_DATE = re.compile(
    r"\bcast\s*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*?\bas\s+(date|datetime|timestamp|time)\b",
    re.IGNORECASE,
)


def find_mistake(db: sqlite3.Connection, finding: Finding) -> str:
    """Return why the answer would certainly be wrong, or an empty text.

    A note beside a wrong answer isn't enough, because a model goes on with the answer.
    """
    columns = [column for table in finding.used_tables for column in table.columns]
    reads_lines = LINES in finding.used_line_tables and finding.tables
    mistake = find_split_table(db, finding.sql, finding.tables[0]) if reads_lines else ""
    mistake = mistake or _find_other_unit(db, finding) or find_truth_value(db, finding)
    mistake = mistake or _find_code_without_quotes(db, finding) or _find_point_in_a_time(finding)
    mistake = mistake or _find_lost_zero(finding)
    mistake = mistake or find_misleading_condition(finding.sql, columns, finding.amounts)
    mistake = mistake or find_mixed_sum(db, finding.sql, finding.amounts)
    mistake = mistake or find_cut_clock(finding.sql, columns)
    mistake = mistake or find_wrong_amounts(db, finding.sql, columns, finding.amounts)
    if mistake := mistake or find_date_in_a_calculation(db, finding):
        return mistake
    code = _NOT_NAMES.sub("''", finding.sql)
    if part := _COMPARES_A_PART.search(code):
        function = next(filter(None, part.groups()))
        return _PART_IS_TEXT.replace("{function}", function)
    if cast := _CAST_TO_A_DATE.search(code):
        kind = cast[1].upper()
        better = _IN_PLACE_OF_A_CAST.get(kind, "to_date(...)")
        return _NO_TYPE.replace("{kind}", kind).replace("{better}", better)
    mistake = _find_unknown_modifier(db, finding.sql)
    if mistake := mistake or find_number_in_quotes(finding.sql, columns, finding.amounts):
        return mistake
    for compound in finding.compounds:
        if mixed := compound.find_mixed_kinds(db):
            conversion = "to_number(...)"
            if not mixed.has_decimals:
                conversion += " for numbers and amounts, or CAST(... AS TEXT) for codes,"
            message = _MIXED_KINDS.replace("{conversion}", conversion)
            return message.replace("{column}", quote(mixed.column))
    return ""


def _find_other_unit(db: sqlite3.Connection, finding: Finding) -> str:
    """Return what to change if a unit is compared with a name that ``unit_of`` doesn't give.

    Beside the right name, the other one does no harm if the answer is the same with both.
    """
    texts = [each for each in read_quoted_texts(finding.sql) if each.function == "unit_of"]
    for each in texts:
        name = finding.amounts.find_name(each.text)
        beside = (one for one in texts if (one.name, one.text) == (each.name, name))
        if name and not (
            any(_are_together(finding.sql, each, one) for one in beside)
            and _has_same_answer(db, finding.sql, each, name)
        ):
            return _OTHER_NAME.format(name=name, text=each.text)
    return ""


def _has_same_answer(db: sqlite3.Connection, sql: str, each: QuotedText, name: str) -> bool:
    """Return whether a question has the same rows with the other name in place of a text."""
    text = "'" + name.replace("'", "''") + "'"
    better = sql[: each.found.start()] + text + sql[each.found.end() :]
    rows, others = (show_rows(db.execute(asked)) for asked in (sql, better))
    return are_same(rows, others, is_ordered=False)


def _are_together(sql: str, one: QuotedText, other: QuotedText) -> bool:
    """Return whether two texts are in one list, one ``CASE``, or in conditions side by side.

    In ``IN ('kg', 'KG')``, the second name does no harm. Alone in a count, it counts nothing.
    """
    first, second = sorted((one.found, other.found), key=lambda found: found.start())
    between = _OR_IN_BRACKETS.sub(" or ", sql[first.end() : second.start()].lower())
    depth = 0
    for word in (found[0] for found in WORD.finditer(between)):
        depth += (word == "(") - (word == ")")
        is_next = word == "," and depth == 0 and one.inside != "in"
        if depth < 0 or is_next or word in _BEGINS_ANOTHER_PART:
            return False
    return True


def _find_unknown_modifier(db: sqlite3.Connection, sql: str) -> str:
    """Return why a call such as ``datetime(due, 'yyyy-mm-dd')`` has no value, or nothing."""
    for each in read_quoted_texts(sql):
        if each.inside not in _TAKES_MODIFIERS or each.before != ",":
            continue
        # Some are only for a number of seconds.
        ask = f"SELECT COALESCE({each.inside}('2026-01-01', ?1), {each.inside}(1767225600, ?1))"  # noqa: S608 (a known function)
        if db.execute(ask, (each.text,)).fetchone() == (None,):
            return _NO_MODIFIER.format(text=each.text, function=each.inside)
    return ""


def _find_point_in_a_time(finding: Finding) -> str:
    """Return what to change if a question looks for the point of ``07.30``, which is ``07:30``."""
    columns = [column for table in finding.used_tables for column in table.columns]
    names = {column.name.lower(): column.name for column in columns if column.gets_colons}
    for each in read_quoted_texts(finding.sql) if names else ():
        is_part = each.before in ("like", "glob") or each.inside in ("split_part", "instr")
        if is_part and each.name in names and "." in each.text:
            return _HAS_A_COLON.format(name=show_name(names[each.name]), text=each.text)
    return ""


def _find_lost_zero(finding: Finding) -> str:
    """Return what to change in ``price LIKE '%.50'``, where the text of 7.50 is 7.5."""
    columns = [column for table in finding.used_tables for column in table.columns]
    numbers = {column.name.lower(): column for column in columns if column.is_number}
    for each in read_quoted_texts(finding.sql):
        column = numbers.get(each.name)
        if not column or each.function or each.before not in ("like", "glob"):
            continue
        if zero := _ENDS_WITH_A_ZERO.fullmatch(each.text):
            number = f"{zero[1] or 7}.{zero[2]}0"
        elif 0 in column.clocks.minutes and (hour := _BEGINS_WITH_THE_HOUR.fullmatch(each.text)):
            number = f"{hour[1]}.00"
        else:
            continue
        name, short = show_name(column.name), f"{float(number):g}"
        return _LOSES_A_ZERO.format(name=name, number=number, short=short, text=each.text)
    return ""


def _find_code_without_quotes(db: sqlite3.Connection, finding: Finding) -> str:
    """Return what to change in ``pos = 1.10``, which finds 1.1, or an empty text."""
    code = _NOT_NAMES.sub(lambda found: "'" * len(found[0]), finding.sql)
    look = Look(db, finding.sql, "_see_code")
    new_names = {name.lower() for name in read_new_names(finding.sql)}

    def _is_a_text(name: str, use: str) -> bool:
        """Return whether a code is in this place, and not a number that was made of codes."""
        places = find_places(name, code, use)
        return bool(places) and (name not in new_names or bool(look.see(places, 1, bool)))

    for table in finding.used_tables:
        for column in table.columns:
            names = find_meanings(finding, [column]).items() if column.is_code else ()
            for name in (name for name, inside in names if inside):
                if _is_sorted_as_a_number(finding.sql, name) and _is_a_text(name, _AS_A_NUMBER):
                    return _IS_NO_NUMBER.format(name=show_name(column.name))
                pattern = _BESIDE_A_NUMBER.replace("{name}", write_pattern(name))
                found = re.search(pattern, code, re.IGNORECASE | re.DOTALL)
                if found and _is_a_text(name, _BESIDE_A_NUMBER):
                    number = next(filter(None, found.groups()))
                    return _NOT_IN_QUOTES.format(
                        name=column.name, code=column.dotted.example, number=number
                    )
    return ""


def _is_sorted_as_a_number(sql: str, name: str) -> bool:
    cast = _AS_A_NUMBER.replace("{name}", write_pattern(name))
    places = (sql[slice(*place)] for place in find_sorted_places(sql))
    return any(re.fullmatch(cast, each, re.IGNORECASE) for each in places)
