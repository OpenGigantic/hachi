"""Find questions that take the text ``TRUE`` for a truth value.

A spreadsheet exports a check box as ``TRUE`` and ``FALSE``. For SQLite, these are texts, and no
text is true, so ``WHERE done`` finds nothing and ``WHERE NOT done`` finds every row.
"""

from __future__ import annotations

import re
import sqlite3
from typing import TYPE_CHECKING

from hachi.tools._amount_conditions import write_pattern
from hachi.tools._column_uses import find_meanings
from hachi.tools._file_table import quote, show_name
from hachi.tools._select_items import read_new_names

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from hachi.tools._amounts import Value
    from hachi.tools._file_table import Column, Table
    from hachi.tools._table_questions import Finding

_IS_A_TEXT = (
    "{name} has texts such as {texts}, and SQLite takes no text for true. Compare the text, as in "
    "{name} = {yes}. To count these rows, use SUM({name} = {yes})."
)
_NOT_CODE = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", re.DOTALL)
_BETWEEN = re.compile(r"\bbetween\b(?:(?!\b(?:between|and)\b).)*\band\b", re.IGNORECASE | re.DOTALL)
_CASES = re.compile(
    r"\"[^\"]*\"|`[^`]*`|\[[^\]]*\]|\b(?:(?P<case>case)\b(?!\s*(?:when|true|false|[01])\b)|case\b|when\b|end\b)",
    re.IGNORECASE,
)
_DIGIT = re.compile(r"[0-9]")
_YES = frozenset({"true", "yes", "y", "t", "x", "ja", "oui", "si", "s\u00ed", "sim", "да", "tak"})
_CHOOSES = frozenset({"case", "iif"})
_SELECTS = re.compile(r"\bselect\b", re.IGNORECASE)
_MOST_VALUES = 3  # Yes, no, and unknown.
_EQUALS = r"(?:==?|<>|!=|is(?:\s+not)?)"
_IS_TRUE = rf"{{name}}\s*{_EQUALS}\s*(?:true|false)\b|\b(?:true|false)\s*{_EQUALS}\s*{{name}}"
_IS_ONE = rf"{{name}}\s*{_EQUALS}\s*[01]\b(?!\.)|(?<![\w.])[01]\s*{_EQUALS}\s*{{name}}"
_IS_BARE = (
    r"\b(?:where|and|or|not|when|on|having)[\s(]*{name}\s*(?:\)\s*,|[\s)]*(?:$|;|\b(?:and|or|group|"
    r"order|limit|then|union|except|intersect|window|select|as)\b))"
    r"|\b(?:sum|avg|total)\s*\(\s*{name}\s*\)|\biif\s*\(\s*{name}\s*,"
    r"|\b(?:where|and|or|not|on|having)\s+{name}\s*\)"  # An inner question ends there.
)

_IS_A_FACTOR = (  # Also in 1 - paid. COUNT(*) paid is a name, and SELECT +paid is no sum.
    r"(?:\b(?!(?:select|all|distinct|by|then|else|when|and|or|not|where|on|having)\b)\w+"
    r"|[\"`\]]|(?<!\*)\))\s*[-+*/]\s*{name}(?!\s*(?:\|\||[<>=!]))"
    r"|{name}\s*(?:[*/+]|-(?!-))\s*[\w\"`(\[]"
    r"|\bcast\s*\(\s*{name}\s+as\s+(?:int|real|num|dec|float|double)"
)


def find_truth_value(db: sqlite3.Connection, finding: Finding) -> str:
    """Return what to change if a question takes a column of texts for truth values."""
    code = _leave_out_texts(finding.sql)
    calculated = _find_calculated(finding.sql)
    look = _Look(db, finding.sql, "_see_factor")
    for table in finding.used_tables:
        for column in table.columns:
            is_other = column.name.lower() in calculated
            if column.numbers or column.is_date or column.amount or is_other:
                continue
            name = write_pattern(column.name)
            is_true = _search(_IS_TRUE, name, code)
            is_named = is_true or _search(f"{_IS_ONE}|{_IS_BARE}", name, code)
            if not is_named and not _search(_IS_A_FACTOR, name, code):
                continue
            texts = _read_texts(db, table, column)
            if not texts or (not is_true and len(texts) > _MOST_VALUES):
                continue
            # A calculation can have a new number with that name, or a table: d.amount * d.id.
            if is_named or look.see(_find_uses(column.name, code, _IS_A_FACTOR)):
                return _advise(show_name(column.name), texts)
    return ""


def find_hidden_truth_value(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if a text stands for a truth value under a new name.

    In a question with several ``SELECT``, the wording doesn't tell what ``paid`` is in each of
    them. So the question runs once more, and a function looks at the values in these places.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long this can take.

    Raises:
        sqlite3.Error: If the question takes too long.
    """
    if len(_SELECTS.findall(finding.sql)) < len(("inner", "outer")):
        return ""
    code = _leave_out_texts(finding.sql)
    look = _Look(db, finding.sql, "_see_truth", limit)
    places = "|".join((_IS_TRUE, _IS_ONE, _IS_BARE, _IS_A_FACTOR))
    for table in finding.used_tables:
        for column in table.columns:
            if column.numbers or column.is_date or column.amount:
                continue
            names = [name for name, inside in find_meanings(finding, [column]).items() if inside]
            uses = [found for name in names if (found := _find_uses(name, code, places))]
            known = _read_texts(db, table, column) if uses else []
            if not 0 < len(known) <= _MOST_VALUES:
                continue
            for found in uses:
                if texts := look.see(found):
                    return _advise(finding.sql[slice(*found[0])], texts, known)
    return ""


def _find_uses(name: str, code: str, places: str) -> list[tuple[int, int]]:
    """Return where a name is in one of these places, with the name of its table before it."""
    pattern = write_pattern(name)
    uses = re.finditer(f"(?=({places.replace('{name}', pattern)}))", code, re.IGNORECASE)
    found = [use.span(1) for use in uses]
    names = [each.span() for each in re.finditer(pattern, code)]
    return [
        (start, end)
        for start, end in names
        if any(first <= start and end <= last for first, last in found)
    ]


class _Look:
    """Runs a question again, and sees which texts are in some places of it.

    Args:
        db: The database with the tables.
        sql: The question.
        name: The function that sees them. Each use gets its own, because SQLite can't replace
            one while a question is open.
        limit: Limits how long this can take.
    """

    def __init__(
        self,
        db: sqlite3.Connection,
        sql: str,
        name: str,
        limit: Callable[[], object] = lambda: None,
    ) -> None:
        self._db = db
        self._sql = sql
        self._name = name
        self._limit = limit
        self._count = 0

    def see(self, places: Collection[tuple[int, int]]) -> list[str]:
        """Return a few texts that are in one of these places.

        Raises:
            sqlite3.Error: If the question takes too long.
        """
        texts: dict[str, None] = {}

        def _see(value: Value) -> Value:
            if isinstance(value, str) and len(texts) <= _MOST_VALUES and not _DIGIT.search(value):
                texts[value] = None
            return value

        self._count += 1
        function, sql = f"{self._name}_{self._count}", self._sql
        for start, end in sorted(places, reverse=True):
            sql = f"{sql[:start]}{function}({sql[start:end]}){sql[end:]}"
        self._db.create_function(function, 1, _see)
        self._limit()
        try:
            for _ in self._db.execute(sql):
                pass
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc):
                raise
            return []  # There is no value, such as in paid.n for a table that is called paid.
        return list(texts)


def _advise(name: str, texts: list[str], known: Collection[str] = ()) -> str:
    """Return the advice to compare the text for yes, also if these rows only have a no."""
    others = known if set(texts) <= set(known) else ()
    yes = next((text for text in (*texts, *others) if text.lower() in _YES), texts[0])
    shown = " and ".join(map(repr, texts[:_MOST_VALUES]))
    return _IS_A_TEXT.format(name=name, texts=shown, yes=repr(yes))


def _leave_out_texts(sql: str) -> str:
    """Return a question of the same length, with only quotes for its texts and comments.

    The ``AND`` of a ``BETWEEN`` is left out, too, because a value is behind it, and so is each
    ``WHEN`` in ``CASE winner WHEN home``. In ``CASE TRUE WHEN paid``, it is a condition.
    """
    code = _NOT_CODE.sub(lambda found: "'" * len(found[0]), sql)
    has_value: list[bool] = []  # For each CASE that is open.

    def _leave_out(found: re.Match[str]) -> str:
        word = found[0].lower()
        if word == "case":
            has_value.append(bool(found["case"]))
        elif word == "end" and has_value:
            has_value.pop()
        elif word == "when" and has_value and has_value[-1]:
            return " " * len(word)
        return found[0]

    code = _CASES.sub(_leave_out, code)
    return _BETWEEN.sub(lambda found: found[0][: -len("and")] + "   ", code)


def _find_calculated(sql: str) -> set[str]:
    """Return the names, in lower case, that stand for a calculation of an inner ``SELECT``.

    In ``WITH t AS (SELECT paid = 'Yes' AS paid FROM bills) SELECT SUM(paid) FROM t``, it is 0 or 1.
    """
    if len(_SELECTS.findall(sql)) < len(("inner", "outer")):
        return set()
    names = read_new_names(sql).items()
    return {
        name
        for name, value in names
        if not value.column and (not value.keeps_values or value.inside & _CHOOSES)
    }


def _search(pattern: str, name: str, code: str) -> bool:
    return bool(re.search(pattern.replace("{name}", name), code, re.IGNORECASE))


def _read_texts(db: sqlite3.Connection, table: Table, column: Column) -> list[str]:
    """Return a few different texts of a column, or nothing if there are other values."""
    name = quote(column.name)
    sql = (
        f"SELECT DISTINCT {name} FROM {quote(table.name)} "  # noqa: S608 (quoted)
        f"WHERE {name} IS NOT NULL LIMIT {_MOST_VALUES + 1}"
    )
    texts = [cell for (cell,) in db.execute(sql)]
    return [] if any(_DIGIT.search(str(text)) for text in texts) else list(map(str, texts))
