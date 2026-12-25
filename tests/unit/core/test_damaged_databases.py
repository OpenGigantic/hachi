"""Finding a damaged SQLite database and moving it aside."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from hachi.core.memory import MemoryIndex
from hachi.core.storage import is_damaged_database, set_aside_database

GARBAGE = b"not a database at all" * 500


@pytest.fixture
def database(tmp_path: Path) -> Path:
    """A healthy database with enough rows for several pages."""
    path = tmp_path / "chats.db"
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE messages (body TEXT)")
        conn.executemany("INSERT INTO messages VALUES (?)", [("hello " * 100,)] * 200)
        conn.commit()
    return path


def test_healthy_missing_and_empty_files_are_not_damaged(database: Path, tmp_path: Path) -> None:
    empty = tmp_path / "empty.db"
    empty.touch()

    assert not is_damaged_database(database, thorough=True)
    assert not is_damaged_database(tmp_path / "missing.db")
    assert not is_damaged_database(empty)


def test_locked_database_is_not_damaged(database: Path) -> None:
    with contextlib.closing(sqlite3.connect(database, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")

        assert not is_damaged_database(database)


def test_file_that_is_no_database_is_damaged_and_stays_as_it_is(tmp_path: Path) -> None:
    path = tmp_path / "chats.db"
    path.write_bytes(GARBAGE)

    assert is_damaged_database(path)
    assert path.read_bytes() == GARBAGE


def test_damage_past_the_start_needs_the_thorough_check(database: Path) -> None:
    content = bytearray(database.read_bytes())
    content[8192:] = b"\xff" * (len(content) - 8192)
    database.write_bytes(content)

    assert not is_damaged_database(database)
    assert is_damaged_database(database, thorough=True)


def test_setting_aside_moves_the_companion_files_too(tmp_path: Path) -> None:
    """An old write-ahead log must not be applied to the new database."""
    path = tmp_path / "chats.db"
    path.write_bytes(GARBAGE)
    Path(f"{path}-wal").write_bytes(b"log")
    Path(f"{path}-shm").write_bytes(b"index")

    kept = set_aside_database(path)

    assert kept.read_bytes() == GARBAGE
    assert Path(f"{kept}-wal").read_bytes() == b"log"
    assert Path(f"{kept}-shm").read_bytes() == b"index"
    assert sorted(tmp_path.iterdir()) == sorted([kept, Path(f"{kept}-wal"), Path(f"{kept}-shm")])


def test_setting_aside_twice_keeps_both_files(tmp_path: Path) -> None:
    path = tmp_path / "chats.db"
    path.write_bytes(b"first")
    first = set_aside_database(path)
    path.write_bytes(b"second")
    second = set_aside_database(path)

    assert (first.read_bytes(), second.read_bytes()) == (b"first", b"second")


def test_damaged_memory_index_is_built_again_from_the_memory_files(tmp_path: Path) -> None:
    """BB-1355: a damaged index turned memory off for the session without a word."""
    index_file = tmp_path / "memory_index.db"
    index_file.write_bytes(GARBAGE)

    MemoryIndex(memory_dir=tmp_path / "memory", db_path=index_file).refresh()

    assert not is_damaged_database(index_file)
    kept = list(tmp_path.glob("memory_index.db.damaged-*"))
    assert [path.read_bytes() for path in kept] == [GARBAGE]
