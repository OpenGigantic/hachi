"""Lets one call at a time change a file of the user, also across chats.

Every tool that changes a file holds it with :func:`hold_files`, from the read to the write.
The locks are files in Hachi's state folder, so no lock file appears beside the user's files,
and every registry and every Hachi process with the same folder shares them.
"""

from __future__ import annotations

import hashlib
import os
import stat
import time
import unicodedata
from contextlib import ExitStack, contextmanager, suppress
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, ParamSpec

from hachi.core.config import get_hachi_paths
from hachi.core.errors import HachiError
from hachi.core.security import is_unneeded
from hachi.core.storage._file_lock import file_lock

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

# A call holds a file for a moment. Only the copy of something large takes longer.
_WAIT_SECONDS = 30.0
_STEP_SECONDS = 0.02
_Arguments = ParamSpec("_Arguments")


class FileBusyError(HachiError):
    """Another call is changing a file, and this one stopped waiting for it."""

    def __init__(self, path: Path, why: str) -> None:
        super().__init__(
            f"Nothing was changed: another call is still changing '{path}', and {why}.",
            code="io.file_busy",
            http_status=409,
        )


def answer_if_busy(tool: Callable[_Arguments, str]) -> Callable[_Arguments, str]:
    """Let *tool* answer with the reason when it stops waiting for a file."""

    @wraps(tool)
    def _answer(*args: _Arguments.args, **kwargs: _Arguments.kwargs) -> str:
        try:
            return tool(*args, **kwargs)
        except FileBusyError as exc:
            return f"Error: {exc}"

    return _answer


@contextmanager
def hold_files(*paths: Path) -> Iterator[None]:
    """Keep every other call from changing the files or folders at *paths*.

    Name all of them at once and don't nest this, or two calls can wait for each other. Don't
    ask the person anything inside the block, because others wait for it.

    Args:
        paths: What the block reads and then changes. They don't have to exist.

    Yields:
        None. The block runs while the locks are held.

    Raises:
        FileBusyError: If a Stop or 30 seconds end the wait. The block doesn't run then.
        OSError: If a lock file can't be written.
    """
    folder = get_hachi_paths().state_dir / "file-locks"
    ends_at = time.monotonic() + _WAIT_SECONDS
    with ExitStack() as held:
        # One order for every caller, so that two calls with two files can't block each other.
        for name in sorted({name for path in paths for name in _name_locks(path)}):
            has_waited = False
            while True:
                if has_waited and is_unneeded():
                    raise FileBusyError(paths[0], "the turn was stopped")
                if has_waited and time.monotonic() >= ends_at:
                    raise FileBusyError(paths[0], "it took too long. Try again")
                try:
                    held.enter_context(file_lock(folder / name, blocking=False))
                    break
                except BlockingIOError:
                    has_waited = True
                    time.sleep(_STEP_SECONDS)
        yield


def _name_locks(path: Path) -> list[str]:
    """Return the names of the locks for *path*, the same ones for every way to write it.

    There are 256 of them for all files, so that they don't pile up. Two files that share one
    wait for each other for a moment.
    """
    real = os.path.realpath(path)
    # Some file systems ignore the case. Where they don't, two files share a lock for a moment.
    folded = unicodedata.normalize("NFC", unicodedata.normalize("NFC", real).casefold())
    names = [folded]
    with suppress(OSError):
        info = Path(real).stat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:  # A hard link has another path.
            names.append(f"{info.st_dev}-{info.st_ino}")
    return [hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()[:2] for name in names]
