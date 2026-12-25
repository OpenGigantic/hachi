"""Find where a question uses a name, and look at the values that arrive there.

A new name can be anything: in ``AVG(version = '3.9') AS share``, the share is a number, and in
``MAX(version) AS v`` it is a version. The wording doesn't tell, but the values do.
"""

from __future__ import annotations

import re
import sqlite3
from typing import TYPE_CHECKING

from hachi.tools._amount_conditions import write_pattern

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from hachi.tools._amounts import Value


def find_places(name: str, code: str, uses: str) -> list[tuple[int, int]]:
    """Return where a question uses a name, with the name of its table before it.

    Args:
        name: The name, such as a column.
        code: The question, without its texts.
        uses: A pattern for the ways to use it that are meant, with ``{name}`` in it.
    """
    pattern = write_pattern(name)
    flags = re.IGNORECASE | re.DOTALL
    found = re.finditer(f"(?=({uses.replace('{name}', pattern)}))", code, flags)
    parts = [use.span(1) for use in found]
    names = [each.span() for each in re.finditer(pattern, code)]
    return [
        (start, end)
        for start, end in names
        if any(first <= start and end <= last for first, last in parts)
    ]


class Look:
    """Runs a question again, and sees which texts arrive in some places of it.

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

    def see(
        self, places: Collection[tuple[int, int]], most: int, is_meant: Callable[[str], bool]
    ) -> list[str]:
        """Return a few different texts that are in one of these places.

        Args:
            places: Where the values are in the question.
            most: How many texts are enough.
            is_meant: Whether a text counts.

        Raises:
            sqlite3.Error: If the question takes too long.
        """
        texts: dict[str, None] = {}

        def _see(value: Value) -> Value:
            if isinstance(value, str) and len(texts) < most and is_meant(value):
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
