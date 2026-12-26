"""Finds a damaged SQLite database, and moves it aside without losing it."""

from __future__ import annotations

import contextlib
import sqlite3
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_DAMAGE_CODES = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
# SQLite keeps unsaved pages in these files next to the database.
_COMPANION_SUFFIXES = ("-wal", "-shm")


def is_damage(exc: BaseException) -> bool:
    """Return whether *exc* says that a database file is damaged. A busy one isn't."""
    code = getattr(exc, "sqlite_errorcode", None)
    # The low byte is the primary code. The rest says more about where it failed.
    return isinstance(code, int) and code & 0xFF in _DAMAGE_CODES


def is_damaged_database(path: Path, *, thorough: bool = False) -> bool:
    """Return whether SQLite can't read the database at *path*. The file isn't changed.

    A missing file, an empty one, and one that is locked aren't damaged.

    Args:
        path: The database file.
        thorough: Read every page. Without it, only the start and the table list are
            read, which takes the same time for a database of any size.
    """
    if not path.is_file():
        return False
    try:
        with contextlib.closing(
            sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=1)
        ) as conn:
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            if thorough:
                return bool(conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok")
    except sqlite3.Error as exc:
        return is_damage(exc)
    return False


def set_aside_database(path: Path) -> Path:
    """Rename the database at *path* so that a new one can be made in its place.

    Its companion files move with it: SQLite would apply an old write-ahead log to the
    new database.

    Args:
        path: The damaged database file.

    Returns:
        Where the file is now, in the same folder.

    Raises:
        OSError: The file can't be renamed.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    kept = path.with_name(f"{path.name}.damaged-{stamp}")
    number = 2
    while kept.exists():
        kept = path.with_name(f"{path.name}.damaged-{stamp}-{number}")
        number += 1
    path.replace(kept)
    for suffix in _COMPANION_SUFFIXES:
        with contextlib.suppress(FileNotFoundError):
            path.with_name(path.name + suffix).replace(kept.with_name(kept.name + suffix))
    return kept
