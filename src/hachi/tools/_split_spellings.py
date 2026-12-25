"""Find groups and joins that fall apart because a file writes one text in two ways.

For SQLite, ``Paris`` and ``paris`` are two cities, so each has its own total, and the one with
the largest total can be the wrong one. The question also runs with one spelling for both.
"""

from __future__ import annotations

import re
from functools import partial
from typing import TYPE_CHECKING

from hachi.tools._file_table import quote, show_name
from hachi.tools._second_answer import IS_RANDOM, are_same, copy_table, copy_the_rest
from hachi.tools._select_items import unquote
from hachi.tools._text_functions import write_small

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterator

    from hachi.tools._amounts import Value
    from hachi.tools._file_table import Column
    from hachi.tools._second_answer import Change
    from hachi.tools._table_questions import Finding

_ARE_APART = (
    "{name} the same text in several spellings, such as {one!r} and {other!r}. SQLite takes "
    "them for different ones, and that changes the answer here. Use {same} to take them "
    "for the same, or {column} COLLATE BINARY to keep them apart, if capital letters have a "
    "meaning, as in mW and MW."
)
_PUTS_TOGETHER = re.compile(
    r"\b(?:group\s+by|partition\s+by|distinct|join|union|intersect|except|in\s*\(\s*select)\b"
    r"|=\s*\w+\s*\.",
    re.IGNORECASE,
)
_COMPARES_COLUMNS = re.compile(
    r"\b(?:join|union|intersect|except|in\s*\(\s*select)\b|=\s*\w+\s*\.", re.IGNORECASE
)
_NAME = r"""(?:\w+\s*\.\s*)?("(?:[^"]|"")+"|`[^`]+`|\[[^\]]+\]|\w+)"""
_TWO_NAMES = re.compile(
    rf"(?={_NAME}\s*(?:==?|<>|!=|\bis\b(?:\s+not)?|(?:\bnot\s+)?\bin\s*\()\s*{_NAME})(?<!\w)",
    re.IGNORECASE,
)
_CASE_OF_A_NAME = re.compile(rf"\bcase\s+{_NAME}\s+when\b(.*?)\bend\b", re.IGNORECASE | re.DOTALL)
_NAME_IN_A_LIST = re.compile(
    rf"(?={_NAME}\s+(?:not\s+)?in\s*\(([^()]*)\))(?<!\w)(?<!\.)", re.IGNORECASE
)
_IN_ONE_SIZE = re.compile(rf"\b(?:lower|upper)\s*\(\s*{_NAME}\s*\)", re.IGNORECASE)
_SIGN = r"\s*(?:==?|<>|!=)\s*"
_WITHOUT_LETTERS = re.compile(  # Such a question knows that the letters can be different.
    rf"\blower\s*\(\s*{_NAME}\s*\){_SIGN}lower\s*\(\s*{_NAME}\s*\)"
    rf"|\bupper\s*\(\s*{_NAME}\s*\){_SIGN}upper\s*\(\s*{_NAME}\s*\)"
    rf"|{_NAME}{_SIGN}{_NAME}\s*collate\s+nocase\b"
    rf"|{_NAME}\s*collate\s+nocase{_SIGN}{_NAME}",
    re.IGNORECASE,
)
_NAME_BEHIND_WHEN = re.compile(rf"\bwhen\s+{_NAME}", re.IGNORECASE)
_QUOTED = re.compile(r"'((?:[^']|'')*)'")
_KEEPS_APART = re.compile(r"\bcollate\s+binary\b", re.IGNORECASE)


def find_split_spellings(
    db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if large and small letters split what belongs together.

    Args:
        db: The database with the tables.
        other: An empty one with the same functions. It gets the tables with one spelling.
        finding: The question.
        limit: Limits what a question can do in the other one, and for how long.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql = finding.sql
    if _KEEPS_APART.search(sql) or IS_RANDOM.search(sql):
        return ""
    # Yes in one column and yes in another only matter if the question compares the two.
    compared = _find_compared(finding)
    is_shared = bool(_COMPARES_COLUMNS.search(sql) or compared)
    if not is_shared and not _PUTS_TOGETHER.search(sql):
        return ""
    spellings = _Spellings(finding.sql, compared, is_shared=is_shared)
    for table in finding.used_tables:
        for column in filter(spellings.has, table.columns):
            query = f"SELECT DISTINCT {quote(column.name)} FROM {quote(table.name)}"  # noqa: S608 (quoted)
            spellings.learn(column, (cell for (cell,) in db.execute(query)))
    if not spellings.example:
        return ""
    for table in finding.tables:
        copy_table(db, other, table, spellings.find_change)
    copy_the_rest(db, other, finding)
    limit()
    rows, others = _show(db.execute(sql)), _show(other.execute(spellings.write_question()))
    if are_same(rows, others, is_ordered=False):
        return ""
    _, first, second = spellings.example
    shown = [show_name(name) for name in spellings.find_columns()]
    return _ARE_APART.format(
        name=f"{_write_list(shown)} {'has' if len(shown) == 1 else 'have'}",
        same=_write_list([f"LOWER({name})" for name in shown]),
        column=shown[-1],
        one=first,
        other=second,
    )


def _write_list(names: list[str]) -> str:
    *others, last = names
    return f"{', '.join(others)}, and {last}" if len(names) > 2 else " and ".join(names)  # noqa: PLR2004


def _find_compared(finding: Finding) -> frozenset[str]:
    """Return the columns of texts that a question compares, as in ``winner = home``.

    ``CASE winner WHEN home THEN 1 END`` and ``winner IN (home, away)`` do that, too. If it also
    compares them without a difference between large and small letters, it means both.
    """
    texts = {
        column.name.lower()
        for table in finding.used_tables
        for column in table.columns
        if _holds_texts(column)
    }
    code = _QUOTED.sub(lambda text: "'" * len(text[0]), finding.sql)
    pairs = [found.groups() for found in _TWO_NAMES.finditer(code)]
    cases = []  # CASE winner WHEN home compares the letters, also beside UPPER(winner).
    for case in _CASE_OF_A_NAME.finditer(code):
        cases += [(case[1], when[1]) for when in _NAME_BEHIND_WHEN.finditer("when" + case[2])]
    for found in _NAME_IN_A_LIST.finditer(code):
        pairs += [(found[1], each.rpartition(".")[2].strip()) for each in found[2].split(",")]
    known = [tuple(filter(None, each.groups())) for each in _WITHOUT_LETTERS.finditer(code)]
    both = {frozenset(unquote(name).lower() for name in pair) for pair in known}
    read, always = (
        [frozenset(unquote(name).lower() for name in pair) for pair in found]
        for found in (pairs, cases)
    )
    asked = [*always, *(pair for pair in read if pair not in both)]
    return frozenset().union(*(pair for pair in asked if pair <= texts))


def _holds_texts(column: Column) -> bool:
    return not (column.is_number or column.is_date or column.is_amount or column.is_code)


class _Spellings:
    """The texts in the columns of a question, each with the spelling that comes first.

    Attributes:
        example: The column with a second spelling of a text, and both spellings, or nothing.
    """

    def __init__(self, sql: str, compared: frozenset[str], *, is_shared: bool) -> None:
        self._compared = compared
        self.example: tuple[str, str, str] | None = None
        self._sql = sql
        code = _QUOTED.sub("''", sql).lower()
        # In GROUP BY LOWER(home), away, only the second column can have two groups for one text.
        self._code = code if is_shared else _IN_ONE_SIZE.sub("", code)
        self._is_shared = is_shared
        self._first: dict[tuple[str, str], str] = {}
        self._columns: dict[tuple[str, str], dict[str, str]] = {}  # The ones that have a text.
        self._split_ones: set[tuple[str, str]] = set()  # Texts with several spellings.

    def has(self, column: Column) -> bool:
        """Return whether the spelling of a column of texts matters in the question."""
        return _holds_texts(column) and column.name.lower() in self._code

    def _find_key(self, column: str, text: str) -> tuple[str, str]:
        return "" if self._is_shared else column.lower(), write_small(text)

    def learn(self, column: Column, cells: Iterator[Value]) -> None:
        """Note the first spelling of each text in a column."""
        for cell in cells:
            if not isinstance(cell, str):
                continue
            key = self._find_key(column.name, cell)
            first = self._first.setdefault(key, cell)
            self._columns.setdefault(key, {}).setdefault(column.name.lower(), column.name)
            if first != cell:
                self._split_ones.add(key)
                self.example = self.example or (column.name, first, cell)

    def find_columns(self) -> list[str]:
        """Return the names of the columns that need ``LOWER``."""
        if not self._is_shared and self.example:
            return [self.example[0]]
        found: dict[str, str] = {}
        others: dict[str, str] = {}
        for key, names in self._columns.items():
            (found if key in self._split_ones else others).update(names)
        if not self._compared.isdisjoint(found):  # LOWER around one of them needs all of them.
            found |= {small: name for small, name in others.items() if small in self._compared}
        return list(found.values())

    def find_change(self, column: Column) -> Change | None:
        """Return what to write for the cells of a column, or None if it stays as it is."""
        return ("TEXT", partial(self._write, column.name)) if self.has(column) else None

    def _write(self, column: str, cell: Value) -> Value:
        if not isinstance(cell, str):
            return cell
        return self._first.get(self._find_key(column, cell), cell)

    def write_question(self) -> str:
        """Return the question, in which a text has the same spelling as in the copy."""
        if not self._is_shared:
            return self._sql
        return _QUOTED.sub(self._write_text, self._sql)

    def _write_text(self, found: re.Match[str]) -> str:
        text = found[1].replace("''", "'")
        return "'" + str(self._write("", text)).replace("'", "''") + "'"


def _show(rows: Iterator[tuple[Value, ...]]) -> Iterator[tuple[str, ...]]:
    for row in rows:
        yield tuple(
            f"{cell:.12g}" if isinstance(cell, (int, float)) else write_small(str(cell))
            for cell in row
        )
