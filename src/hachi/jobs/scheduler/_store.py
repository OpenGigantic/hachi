"""JSON persistence for schedules, safe across threads and processes."""

from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

from hachi.core.storage import atomic_write_json, file_lock, quarantine_corrupt_file
from hachi.jobs.scheduler._runs import RunLog
from hachi.jobs.scheduler._schedule import Schedule

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

logger = logging.getLogger(__name__)

# What bad or too deeply nested JSON, or a record that isn't a schedule, raises.
_UNREADABLE = (ValueError, TypeError, KeyError, RecursionError)


class ScheduleStore:
    """JSON-backed persistence for schedules (survives restart).

    **Cross-process safety**: a cross-process advisory file lock
    (:func:`hachi.core.storage.file_lock`) and an in-process lock guard every access. To
    change the schedules, hold :meth:`locked` around :meth:`read` and :meth:`write`, so a
    change that another process made in between isn't lost (BB-408).

    **Atomic writes**: the file is replaced as a whole, so a crash never leaves half of one.

    Attributes:
        runs: The runs of the schedules, which the same lock covers.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.RLock()
        self.runs = RunLog(path.with_name(f"{path.stem}-runs.json"))

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Keep every other thread and process out of the schedules and their runs.

        The lock can't be taken twice, so :meth:`load` and :meth:`save` would wait forever
        in this block.
        """
        with self._lock, file_lock(self._path):
            yield

    def read(self) -> list[Schedule] | None:
        """Return the saved schedules, or None if the file is damaged. Needs :meth:`locked`.

        A damaged file is renamed, so that the next write doesn't replace what is in it.

        Raises:
            OSError: If the file is there but can't be opened.
        """
        try:
            return self._parse()
        except _UNREADABLE as e:
            logger.warning("Failed to load schedules from %s: %s", self._path, e)
            quarantine_corrupt_file(self._path)
            return None

    def write(self, schedules: list[Schedule]) -> None:
        """Replace the saved schedules. Needs :meth:`locked`."""
        atomic_write_json(self._path, [s.to_dict() for s in schedules])

    def load(self) -> list[Schedule]:
        """Return the saved schedules, or none if the file can't be read."""
        with self.locked():
            try:
                return self._parse()
            except (OSError, *_UNREADABLE) as e:
                logger.warning("Failed to load schedules from %s: %s", self._path, e)
                return []

    def save(self, schedules: list[Schedule]) -> None:
        """Replace the saved schedules, whatever another process wrote in the meantime."""
        with self.locked():
            self.write(schedules)

    def _parse(self) -> list[Schedule]:
        if not self._path.exists():
            return []
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        return [Schedule.from_dict(d) for d in raw]
