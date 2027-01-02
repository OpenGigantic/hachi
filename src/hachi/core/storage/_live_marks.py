"""Marks that show every process what a running Hachi holds, such as an open conversation.

A mark is a locked file. The system releases the lock when its process ends, however that
happens, so a mark never outlives a crash.
"""

from __future__ import annotations

import uuid
from contextlib import ExitStack, contextmanager, suppress
from typing import TYPE_CHECKING, NamedTuple

from hachi.core.storage._file_lock import file_lock

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_THIS_PROCESS = uuid.uuid4().hex
_DIGITS = 9


class _Mark(NamedTuple):
    key: str
    rank: int
    process: str


class LiveMarks:
    """The marks in one folder, each for a key that several processes can hold at a time."""

    def __init__(self, folder: Path) -> None:
        """Use a folder that holds nothing else.

        Args:
            folder: The folder, which is created when the first mark is set.
        """
        self._folder = folder

    @contextmanager
    def hold(self, key: str, rank: int = 0, *, alone: bool = False) -> Iterator[None]:
        """Mark *key* as held by this process, until the block or the process ends.

        Args:
            key: What this process holds, such as the id of a conversation.
            rank: Which holder counts if there are several: the one with the highest rank.
            alone: Set the mark only if no other process holds *key*.

        Raises:
            BlockingIOError: If *alone* is set and another process holds *key*.
        """
        path = self._folder / f"{key}.{rank:0{_DIGITS}}.{_THIS_PROCESS}.{uuid.uuid4().hex}"
        with ExitStack() as held:
            with file_lock(self._folder / "all"):  # Nobody may see it before it is locked.
                living = self._read_living()
                if alone and any(m.key == key and m.process != _THIS_PROCESS for m in living):
                    raise BlockingIOError(f"Another process holds {key}")
                held.callback(_delete, path.with_name(f"{path.name}.lock"))
                held.enter_context(file_lock(path, blocking=False))
            yield

    def is_held(self, key: str) -> bool:
        """Return whether a running process holds *key*."""
        return self._holder(key) is not None

    def is_held_elsewhere(self, key: str, least_rank: int = 0) -> bool:
        """Return whether another running process holds *key*, and with the highest rank.

        Args:
            key: What a process can hold.
            least_rank: Don't count a holder with a lower rank.
        """
        return self._holder(key, least_rank) not in {None, _THIS_PROCESS}

    def read_held(self) -> set[str]:
        """Return every key that a running process holds."""
        if not self._folder.is_dir():
            return set()
        with file_lock(self._folder / "all"):
            return {mark.key for mark in self._read_living()}

    def _holder(self, key: str, least_rank: int = 0) -> str | None:
        if not self._folder.is_dir():
            return None
        with file_lock(self._folder / "all"):
            living = self._read_living()
        marks = [mark for mark in living if mark.key == key and mark.rank >= least_rank]
        return max(marks, key=lambda mark: mark.rank).process if marks else None

    def _read_living(self) -> list[_Mark]:
        """Return the marks of running processes, and delete the others."""
        living = []
        for lock_file in self._folder.glob("*.*.*.*.lock"):
            path = lock_file.with_suffix("")
            try:
                with file_lock(path, blocking=False):
                    pass
            except BlockingIOError:
                key, rank, process, _ = path.name.rsplit(".", 3)
                living.append(_Mark(key, int(rank), process))
            else:
                _delete(lock_file)
        return living


def _delete(lock_file: Path) -> None:
    with suppress(OSError):  # Windows refuses it while another process looks at it.
        lock_file.unlink()
