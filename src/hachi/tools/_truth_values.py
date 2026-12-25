"""Find questions that take the text ``TRUE`` for a truth value.

A spreadsheet exports a check box as ``TRUE`` and ``FALSE``. For SQLite, these are texts, and no
text is true, so ``WHERE done`` finds nothing and ``WHERE NOT done`` finds every row.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._amount_conditions import write_pattern
from hachi.tools._file_table import quote, show_name
from hachi.tools._select_items import read_new_names

if TYPE_CHECKING:
    import sqlite3

    from hachi.tools._file_table import Column, Table
    from hachi.tools._table_questions import Finding

_IS_A_TEXT = (
    "{name} has texts such as {texts}, and SQLite takes no text for true. Compare the text, as in "
    "{name} = {yes}. To count these rows, use SUM({name} = {yes})."
)
_NOT_CODE = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", re.DOTALL)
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
)


def find_truth_value(db: sqlite3.Connection, finding: Finding) -> str:
    """Return what to change if a question takes a column of texts for truth values."""
    code = _NOT_CODE.sub("''", finding.sql)
    calculated = _find_calculated(finding.sql)
    for table in finding.used_tables:
        for column in table.columns:
            is_other = column.name.lower() in calculated
            if column.numbers or column.is_date or column.amount or is_other:
                continue
            name = write_pattern(column.name)
            is_true = _search(_IS_TRUE, name, code)
            if not is_true and not _search(f"{_IS_ONE}|{_IS_BARE}", name, code):
                continue
            texts = _read_texts(db, table, column)
            if texts and (is_true or len(texts) <= _MOST_VALUES):
                yes = next((text for text in texts if text.lower() in _YES), texts[0])
                shown = " and ".join(map(repr, texts[:_MOST_VALUES]))
                return _IS_A_TEXT.format(name=show_name(column.name), texts=shown, yes=repr(yes))
    return ""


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
    return [] if any(re.search(r"[0-9]", str(text)) for text in texts) else list(map(str, texts))
