"""The delegation log in the memory records."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from hachi.core.memory import (
    Delegation,
    FTS5MemoryProvider,
    MemoryIndex,
    MemoryRecords,
    MemoryWriter,
)

FIX = Delegation(
    role="coder",
    task="Fix the login bug in auth.py.",
    status="success",
    summary="Patched the token check.",
    duration_seconds=12.5,
    iterations=4,
    tokens=900,
)
SUMMARIZE = Delegation(
    role="analyst", task="Summarize the error logs.", status="error", summary="Timed out."
)


def _provider(tmp_path: Path, *, records: bool = True) -> FTS5MemoryProvider:
    memory_dir = tmp_path / "memory"
    index = MemoryIndex(memory_dir=memory_dir, db_path=tmp_path / "index.db")
    provider = FTS5MemoryProvider()
    provider.attach_graph_index(index)
    provider.attach_memory_writer(MemoryWriter(memory_dir=memory_dir, graph_index=index))
    if records:
        provider.attach_records(MemoryRecords(tmp_path / "records.db"))
    return provider


def test_the_records_keep_delegations_newest_first_and_out_of_recall(tmp_path: Path) -> None:
    provider = _provider(tmp_path)

    assert provider.log_delegation(FIX)
    provider.log_delegation(SUMMARIZE)

    logged = provider.search_delegations("recent delegation", 10)
    assert [(d.role, d.status) for d in logged] == [("analyst", "error"), ("coder", "success")]
    coder = logged[1]
    assert coder.text == (
        "[coder] [success] Fix the login bug in auth.py.\nResult: Patched the token check."
    )
    assert (coder.duration_seconds, coder.iterations) == (12.5, 4)
    assert [d.role for d in provider.search_delegations("recent delegation", 1)] == ["analyst"]
    assert provider.search("login bug token check", 5) == []


def test_without_records_the_log_keeps_nothing(tmp_path: Path) -> None:
    provider = _provider(tmp_path, records=False)

    assert provider.log_delegation(FIX) == ""
    assert provider.search_delegations("recent delegation", 10) == []


@pytest.mark.parametrize("columns", [(), ("session_id",)], ids=["0.4.0", "before BB-765"])
def test_the_records_of_an_older_version_stay_readable(
    tmp_path: Path, columns: tuple[str, ...]
) -> None:
    file = tmp_path / "records.db"
    more = "".join(f", {column} TEXT NOT NULL DEFAULT ''" for column in columns)
    with closing(sqlite3.connect(file)) as conn:
        conn.execute(
            "CREATE TABLE delegations (id TEXT PRIMARY KEY, role TEXT NOT NULL,"
            " task TEXT NOT NULL, status TEXT NOT NULL, summary TEXT NOT NULL,"
            " duration_seconds REAL NOT NULL, iterations INTEGER NOT NULL,"
            f" tokens INTEGER NOT NULL, created_at TEXT NOT NULL{more})"
        )
        conn.execute(
            "INSERT INTO delegations (id, role, task, status, summary, duration_seconds,"
            " iterations, tokens, created_at) VALUES ('d', 'coder', 'Old.', 'success', 'Done.',"
            " 1, 1, 1, '2026-01-01T00:00:00+00:00')"
        )
        conn.commit()

    records = MemoryRecords(file)
    records.log_delegation(FIX)

    assert [logged.role for logged in MemoryRecords(file).read_delegations(10)] == ["coder"] * 2
