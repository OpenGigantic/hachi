"""Cross-platform advisory file lock for safe concurrent file access.

Provides a single context manager :func:`file_lock` that serializes access to a
shared file across **multiple processes**, as well as threads.

Platform strategy
-----------------
- **Windows**: ``msvcrt.locking`` on a companion ``.lock`` file adjacent to the
  target.  ``msvcrt.locking`` is a mandatory (byte-range) lock;  it blocks any
  other process that tries to lock the same byte range simultaneously.
- **POSIX**: ``fcntl.flock(LOCK_EX)`` on the same companion file.  ``flock`` is
  advisory but honored by every CPython process.

The lock file is created automatically and is never deleted (deletion under a lock
is a TOCTOU race on Windows); its presence on disk is harmless.

Usage::

    with file_lock(Path("/var/data/schedules.json")):
        data = path.read_text()
        path.write_text(mutate(data))

The returned context manager is **not** reentrant on Windows (``msvcrt.locking``
does not support nested locks from the *same* process on the same byte range) and
is not reentrant on POSIX either (``flock`` is per file-descriptor, so a second
``flock(LOCK_EX)`` from the same process on a *different* fd deadlocks, and this
module always opens a fresh fd per ``__enter__``, so nested calls deadlock).
Callers should not nest :func:`file_lock` on the same path.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from errno import EACCES
from pathlib import Path

from hachi.core.errors import HachiError


def _lock_path(path: Path) -> Path:
    """Return the companion lock-file path for *path*."""
    return path.with_suffix(path.suffix + ".lock")


if sys.platform == "win32":
    import msvcrt

    @contextmanager
    def file_lock(path: Path, *, blocking: bool = True) -> Generator[None, None, None]:
        """Acquire an exclusive advisory lock on *path* for the duration of the block.

        Args:
            path: The file whose access you want to serialize.  A companion
                  ``<path>.lock`` file is created/used as the lock target.
            blocking: If false, raise BlockingIOError when the lock is held.

        Yields:
            None. The block runs while the lock is held.
        """
        lock_file = _lock_path(path)
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR)
        try:
            # Lock exactly 1 byte at the current position (offset 0).
            # msvcrt.locking blocks until the lock is acquired (LK_LOCK retries
            # for ~10 s then raises OSError; use LK_NBLCK if you want a quick
            # fail).  LK_LOCK is the blocking / retrying variant.
            try:
                msvcrt.locking(fd, msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
            except PermissionError as exc:
                if blocking:
                    raise
                raise BlockingIOError("Lock already held") from exc
            try:
                yield
            finally:
                # Seek back to byte 0 before unlocking (locking is positional).
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)

else:
    import fcntl

    @contextmanager
    def file_lock(path: Path, *, blocking: bool = True) -> Generator[None, None, None]:
        """Acquire an exclusive advisory lock on *path* for the duration of the block.

        Args:
            path: The file whose access you want to serialize.  A companion
                  ``<path>.lock`` file is created/used as the lock target.
            blocking: If false, raise BlockingIOError when the lock is held.

        Yields:
            None. The block runs while the lock is held.
        """
        lock_file = _lock_path(path)
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_file, "a", encoding="utf-8") as fh:
            flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
            fcntl.flock(fh.fileno(), flags)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


class NotWritableError(HachiError):
    """A file can't be replaced, because Hachi can't write to its folder."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(
            f"Hachi can't change {path}: {reason}. Make sure that it can write to the folder, "
            "and try again.",
            code="io.not_writable",
        )


@contextmanager
def lock_to_replace(path: Path) -> Generator[None, None, None]:
    """Hold the lock of *path* for a change that reads the file and then replaces it.

    Args:
        path: The file to change.

    Yields:
        None. The block runs while the lock is held.

    Raises:
        NotWritableError: If the file can't be replaced or locked. The block doesn't run then.
    """
    with ExitStack() as held:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not os.access(path.parent, os.W_OK):
                raise PermissionError(EACCES, os.strerror(EACCES))
            held.enter_context(file_lock(path))
        except OSError as exc:
            raise NotWritableError(path, exc.strerror or str(exc)) from exc
        yield
