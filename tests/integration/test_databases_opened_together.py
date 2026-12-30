"""Several Hachi processes open the databases of a new installation at the same time."""

from __future__ import annotations

import multiprocessing
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from hachi.core.memory import MemoryIndex
from hachi.core.runtime.store import RunStateStore
from hachi.core.sessions import SessionStore
from hachi.core.storage import FileMetaStore
from hachi.jobs.queue import SQLiteJobQueue

if TYPE_CHECKING:
    from multiprocessing.synchronize import Barrier

_PROCESSES = 5
_INSTALLATIONS = 40

_OPENERS: dict[str, Callable[[Path], object]] = {
    "memory index": lambda path: MemoryIndex(path.with_name("memory"), path),
    "sessions": lambda path: SessionStore(db_path=str(path)),
    "jobs": SQLiteJobQueue,
    "runs": RunStateStore,
    "files": FileMetaStore,
}


def _open_each(name: str, root: Path, start: Barrier) -> None:
    opened, failures = [], []
    for n in range(_INSTALLATIONS):
        start.wait(timeout=60)
        try:
            opened.append(_OPENERS[name](root / f"{n}.db"))
        except sqlite3.OperationalError as exc:
            failures.append(str(exc))
    if failures:
        sys.exit(f"{len(failures)} of {_INSTALLATIONS} failed: {failures[0]}")


@pytest.mark.parametrize("name", _OPENERS)
def test_processes_that_start_together_can_all_open_a_new_database(
    name: str, tmp_path: Path
) -> None:
    """BB-1428: one of them failed with "database is locked" or "table already exists"."""
    context = multiprocessing.get_context("spawn")
    start = context.Barrier(_PROCESSES)
    processes = [
        context.Process(target=_open_each, args=(name, tmp_path, start)) for _ in range(_PROCESSES)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=120)

    assert [process.exitcode for process in processes] == [0] * _PROCESSES
