"""A session store that closes while another thread uses it."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_CLOSE_DURING_READS = """
import sqlite3, sys, threading
from hachi.core.sessions import SessionStore

errors = set()

def read(store, is_reading):
    try:
        while True:
            store.get_recent_sessions(limit=5)
            is_reading.set()
    except sqlite3.ProgrammingError as exc:
        errors.add(str(exc))

for _ in range(60):
    store = SessionStore(db_path=sys.argv[1])
    store.start_session(model="gpt-4o")
    started = [threading.Event() for _ in range(6)]
    readers = [threading.Thread(target=read, args=(store, event)) for event in started]
    for reader in readers:
        reader.start()
    for event in started:
        event.wait()
    store.shutdown()
    for reader in readers:
        reader.join()
print(errors)
"""


def test_a_store_that_closes_during_reads_gives_an_error_and_no_crash(tmp_path: Path) -> None:
    """BB-723. The test has a process of its own, because the fault ends all of Python."""
    ran = subprocess.run(  # noqa: S603 - the program is above
        [sys.executable, "-c", _CLOSE_DURING_READS, str(tmp_path / "sessions.db")],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert ran.returncode == 0, ran.stderr[:2_000]
    assert ran.stdout.strip() == "{'Cannot operate on a closed database.'}"
