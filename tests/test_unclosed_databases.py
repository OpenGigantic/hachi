"""BB-985: the warning about a database that a test didn't close kept its files open."""

from __future__ import annotations

import gc
import os
import sqlite3
import sys
from contextlib import suppress
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no /dev/fd")


def _is_open(path: Path) -> bool:
    """Return whether this process has a file open."""
    number = path.stat().st_ino
    for name in os.listdir("/dev/fd"):
        with suppress(OSError):
            if os.fstat(int(name)).st_ino == number:
                return True
    return False


@pytest.fixture(scope="module")
def database(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("unclosed") / "notes.db"


@pytest.mark.filterwarnings("default:unclosed database:ResourceWarning")
def test_a_database_that_is_left_open(database: Path) -> None:
    """Leave one open on purpose, so that pytest gets a warning about it, as with coverage."""
    db = sqlite3.connect(database)
    db.execute("CREATE TABLE notes (text)")
    assert _is_open(database)

    del db
    gc.collect()  # The warning comes now, and it holds the database again.


def test_a_warning_does_not_keep_a_database_open(database: Path) -> None:
    gc.collect()

    assert not _is_open(database)
