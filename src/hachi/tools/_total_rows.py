"""Find rows that repeat others, such as ``Total,,350`` below 100 and 250.

A question that adds up such a column counts everything twice, and "the largest sale" is the total.
A word alone doesn't make a total, because a shop can be called Total. So the numbers have to say
the same.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hachi.tools._file_table import quote, show_name
from hachi.tools._second_answer import COMPARES_ALL, IS_RANDOM, copy_table, copy_the_rest, show_rows

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Sequence

    from hachi.tools._file_table import Table
    from hachi.tools._table_questions import Finding

_WORDS = (
    r"(?:sub|grand)?[- ]?totals?|totale[ns]?|totaux|totaal|subtotaal|toplam|sums?|summe|summa|suma|"
    r"soma|somme|somma|(?:end|zwischen|gesamt)summe|gesamt|insgesamt|saldo|razem|celkem|spolu|"
    r"jumlah|yhteens\u00e4|i alt|\u00f6sszesen|\u0438\u0442\u043e\u0433\u043e|\u0432\u0441\u0435"
    r"\u0433\u043e|\u03c3\u03cd\u03bd\u03bf\u03bb\u03bf|\u5408\u8ba1|\u603b\u8ba1|\u5c0f\u8ba1|"
    r"\u5408\u8a08|\u5c0f\u8a08|\u7dcf\u8a08|\u7e3d\u8a08|\ud569\uacc4|\u0915\u0941\u0932|"
    r"\u092f\u094b\u0917|\u0627\u0644\u0645\u062c\u0645\u0648\u0639"
)
_MEANS = r"averages?|avg|mean|durchschnitt|mittelwert|schnitt|moyenne|media|promedio|gemiddelde"
_IS_TOTAL = re.compile(rf"(?<![^\W\d_])(?:{_WORDS})(?![^\W\d_])", re.IGNORECASE)
_IS_MEAN = re.compile(rf"(?<![^\W\d_])(?:{_MEANS})(?![^\W\d_])", re.IGNORECASE)
_QUOTED = re.compile(r"'((?:[^']|'')*)'")
_LEAST_ROWS = 2
_CLOSE = 0.0051  # Each amount above a total can be rounded to cents.
_HALF = 0.51  # How far a mean without decimals can be from the exact one.
_MOST_NAMED = 5
_REPEATS = (
    "The {rows} in {table} {repeat} the rows above, so {pronoun} would be counted, too, and that "
    "changes the answer. Leave {object} out with WHERE {condition}."
)
_ASK_FOR_IT = " For the number in such a row, name it in the question, such as {label!r}."


def find_total_rows(
    db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if rows with totals change the answer.

    Args:
        db: The database with the tables.
        other: An empty one with the same functions. It gets the tables without these rows.
        finding: The question.
        limit: Limits what a question can do in the other one, and for how long.
    """
    if IS_RANDOM.search(finding.sql):
        return ""
    tables = finding.tables if COMPARES_ALL.search(finding.sql) else finding.used_tables
    totals = [found for table in tables if (found := _find_totals(finding, table)).places]
    labels = {label for found in totals for label in found.labels}
    if not totals or _asks_for_them(finding.sql, labels):
        return ""
    for table in finding.tables:
        copy_table(db, other, table, lambda _: None)
    for found in totals:
        places = ", ".join(map(str, found.places))
        other.execute(f"DELETE FROM {quote(found.table.name)} WHERE rowid IN ({places})")  # noqa: S608 (numbers)
    copy_the_rest(db, other, finding)
    limit()
    rows = Counter(show_rows(db.execute(finding.sql)))
    others = Counter(show_rows(other.execute(finding.sql)))
    # A list that also shows the row with its label tells what it is.
    if not others - rows and all(not labels.isdisjoint(row) for row in rows - others):
        return ""
    return totals[0].explain(db)


def _asks_for_them(sql: str, labels: set[str]) -> bool:
    texts = [text.replace("''", "'") for text in _QUOTED.findall(sql)]
    return any(text in labels or _IS_TOTAL.search(text) or _IS_MEAN.search(text) for text in texts)


@dataclass(slots=True)
class _Totals:
    """The rows of a table that repeat others.

    Attributes:
        table: The table.
        places: Their numbers, from 1.
        labels: The texts that name them.
        columns: The columns with these texts, or an empty one for a row without a text.
    """

    table: Table
    places: list[int] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)

    def add(self, place: int, column: str, label: str = "") -> None:
        self.places.append(place)
        self.columns.append(column)
        if label:
            self.labels.append(label)

    def explain(self, db: sqlite3.Connection) -> str:
        is_one = len(self.places) == 1
        named = ", ".join(repr(label) for label in dict.fromkeys(self.labels[:_MOST_NAMED]))
        rows = f"row{'' if is_one else 's'} {named}" if named else "last row"
        message = _REPEATS.format(
            rows=rows,
            table=show_name(self.table.name),
            repeat="repeats" if is_one else "repeat",
            pronoun="it" if is_one else "they",
            object="it" if is_one else "them",
            condition=self._find_condition(db),
        )
        return message + (_ASK_FOR_IT.format(label=self.labels[0]) if self.labels else "")

    def _find_condition(self, db: sqlite3.Connection) -> str:
        """Return the shortest condition that keeps each other row."""
        tries = []
        for name in dict.fromkeys(self.columns):
            column, labels = show_name(name), list(dict.fromkeys(self.labels))
            texts = ["'" + label.replace("'", "''") + "'" for label in labels]
            if not labels:
                tries.append(f"{column} IS NOT NULL")
            elif len(labels) == 1:
                tries.append(f"{column} IS NOT {texts[0]}")
            elif len(labels) <= _MOST_NAMED:
                tries.append(f"COALESCE({column}, '') NOT IN ({', '.join(texts)})")
            word = _IS_TOTAL.search(labels[0]) if labels else None
            if word:
                tries.append(f"COALESCE({column}, '') NOT LIKE '%{word[0]}%'")
        places = ", ".join(map(str, self.places))
        for condition in tries:
            sql = f"SELECT COUNT(*), SUM(rowid IN ({places})) FROM {quote(self.table.name)}"  # noqa: S608 (numbers)
            left_out, right = db.execute(f"{sql} WHERE NOT ({condition})").fetchone()
            if left_out == right == len(self.places):
                return condition
        return f"rowid NOT IN ({places})"


def _find_totals(finding: Finding, table: Table) -> _Totals:
    """Return the rows whose words and numbers both say that they repeat the rows above."""
    found = _Totals(table)
    numbers = [n for n, column in enumerate(table.columns) if column.is_number or column.is_amount]
    texts = [n for n in range(len(table.columns)) if n not in numbers]
    filled = texts  # The columns that have a text in each row so far.
    sums = _Sums(dict.fromkeys(numbers, 0.0), dict.fromkeys(numbers, 0.0))
    for place, row in enumerate(finding.read_values(table), 1) if numbers and texts else ():
        cells = [(n, row[n]) for n in numbers]
        read = [
            (n, finding.amounts.find_number(cell) if isinstance(cell, str) else cell)
            for n, cell in cells
        ]
        values = [(n, float(x)) for n, x in read if isinstance(x, (int, float)) and x]
        kind = sums.find_repeated(values)
        name = _find_name(row, texts, kind) if kind else None
        if name is not None:
            found.add(place, table.columns[name].name, str(row[name]))
        elif filled and place == table.count and sums.repeat_all(values, row, texts):
            found.add(place, table.columns[filled[0]].name)
        else:
            sums.add(values)
            filled = [n for n in filled if row[n] is not None]
            continue
        sums.begin()
    return found


def _find_name(row: Sequence[object], texts: Sequence[int], kind: re.Pattern[str]) -> int | None:
    """Return the column with the text that calls a row a total, or None."""
    return next((n for n in texts if isinstance(row[n], str) and kind.search(str(row[n]))), None)


@dataclass(slots=True)
class _Sums:
    """The sums of all rows so far, and of those since the last total, for each column."""

    whole: dict[int, float]
    since: dict[int, float]
    rows: int = 0
    rows_since: int = 0

    def add(self, values: Sequence[tuple[int, float]]) -> None:
        self.rows += 1
        self.rows_since += 1
        for place, number in values:
            self.whole[place] += number
            self.since[place] += number

    def begin(self) -> None:
        """Begin a new part of the table, below a total."""
        self.rows_since = 0
        self.since = dict.fromkeys(self.since, 0.0)

    def repeat_all(
        self, values: Sequence[tuple[int, float]], row: Sequence[object], texts: Sequence[int]
    ) -> bool:
        """Return whether a row without a text only has the sums of all rows above."""
        if not values or self.rows < _LEAST_ROWS or any(row[n] is not None for n in texts):
            return False
        return all(abs(number - self.whole[n]) <= _CLOSE * self.rows for n, number in values)

    def find_repeated(self, values: Sequence[tuple[int, float]]) -> re.Pattern[str] | None:
        """Return the words for a row in which a number is the sum of those above, or their mean."""
        for sums, rows in ((self.whole, self.rows), (self.since, self.rows_since)):
            if rows < _LEAST_ROWS:
                continue
            for place, number in values:
                if abs(number - sums[place]) <= _CLOSE * rows:
                    return _IS_TOTAL
                mean = sums[place] / rows
                if abs(number - mean) <= _HALF and number in (
                    round(mean),
                    round(mean, 1),
                    round(mean, 2),
                ):
                    return _IS_MEAN
        return None
