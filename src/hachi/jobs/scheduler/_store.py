"""JSON persistence for schedules, safe across threads and processes."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import threading
from pathlib import Path

from hachi.core.storage import file_lock
from hachi.jobs.scheduler._schedule import Schedule

logger = logging.getLogger(__name__)


class ScheduleStore:
    """JSON-backed persistence for schedules (survives restart).

    **Cross-process safety**: reads and writes are serialized with a cross-process
    advisory file lock (:func:`hachi.core.storage.file_lock`) in addition to
    the in-process :class:`threading.RLock`.  This prevents the TUI process and a
    background daemon that share the same ``schedules.json`` from racing each other
    (last-write-wins corruption, double-fires on stale ``next_run``).

    **Atomic saves**: :meth:`save` writes to a sibling temp file and uses
    :meth:`pathlib.Path.replace` (atomic on Windows and POSIX when source/dest are on the
    same filesystem) so a crash mid-write never leaves a partial/corrupt JSON file.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.RLock()

    def load(self) -> list[Schedule]:
        """Load schedules from disk, acquiring both the in-process and file locks."""
        with self._lock, file_lock(self._path):
            if not self._path.exists():
                return []
            # An unreadable file, bad or too deeply nested JSON, or a record that
            # isn't a schedule.
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                return [Schedule.from_dict(d) for d in raw]
            except (OSError, ValueError, TypeError, KeyError, RecursionError) as e:
                logger.warning("Failed to load schedules from %s: %s", self._path, e)
                return []

    def save(self, schedules: list[Schedule]) -> None:
        """Persist schedules atomically via a temp file and ``Path.replace``."""
        with self._lock, file_lock(self._path):
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps([s.to_dict() for s in schedules], indent=2)
            # Write to a sibling temp file first; the replace is atomic when
            # source and destination are on the same filesystem volume.
            fd, tmp_name = tempfile.mkstemp(
                dir=self._path.parent,
                prefix=".schedules-",
                suffix=".tmp",
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                tmp_path.replace(self._path)
            except Exception:
                # Best-effort cleanup of the temp file on failure.
                with contextlib.suppress(OSError):
                    tmp_path.unlink()
                raise
