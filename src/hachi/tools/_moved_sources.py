"""Remove what a move has copied to another disk, and keep what changed during the copy.

A copy takes time, and other programs go on saving files. So a move notes what is at its source
before it copies, and then removes only what is still exactly that.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.tools._native_commands import NativeCommandError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

# Some disks keep the time of a change only to two seconds, so two changes can look like one.
_COARSEST_TIME_SECONDS = 2.0
_MOST_NAMED = 5


@dataclass(frozen=True, slots=True)
class SourceNote:
    """What was at the source of a move before the copy began.

    Attributes:
        source: The file, folder, or link that moves.
        entries: The state of the source and of everything in it. No link is followed.
        taken_at: The time before the first of them was read, in seconds.
    """

    source: Path
    entries: Mapping[Path, os.stat_result]
    taken_at: float


def note_source(source: Path) -> SourceNote:
    """Note what is at *source* now."""
    taken_at = time.time()
    entries: dict[Path, os.stat_result] = {}
    for entry in _list_entries(source):
        with suppress(FileNotFoundError):  # Another program removed it just now.
            entries[entry] = entry.lstat()
    return SourceNote(source, entries, taken_at)


def remove_source(note: SourceNote, copy: Path) -> None:
    """Remove what was copied and hasn't changed since, and each folder that is empty then.

    Args:
        note: What was at the source before the copy.
        copy: The path of the finished copy.

    Raises:
        NativeCommandError: If something stays. The message says what, and where the rest is.
    """
    source = note.source
    problem: OSError | None = None
    try:
        source.lstat()  # Another program can have given it another name.
        for entry in _list_entries(source):
            if _is_as_copied(entry, note, copy):
                _remove(entry)
    except OSError as exc:
        problem = exc
    there = [entry for entry in _list_entries(source) if os.path.lexists(entry)]
    late = [entry for entry in there if not _is_as_copied(entry, note, copy)]
    if late or problem is not None:
        raise NativeCommandError(_describe_rest(source, copy, late, problem))


def _list_entries(source: Path) -> list[Path]:
    """Return everything in *source*, and then itself, so that a folder follows its content."""
    if source.is_symlink():
        return [source]
    walk = os.walk(source, topdown=False)
    inside = [Path(place, name) for place, folders, files in walk for name in (*files, *folders)]
    return [*inside, source]


def _is_as_copied(entry: Path, note: SourceNote, copy: Path) -> bool:
    """Return whether *entry* is in the copy, and certainly hasn't changed since the note."""
    before = note.entries.get(entry)
    copied = copy / entry.relative_to(note.source)
    if before is None or not os.path.lexists(copied):
        return False
    changed_at = max(before.st_mtime, before.st_ctime)
    has_clear_time = before.st_nlink == 1 and note.taken_at - changed_at > _COARSEST_TIME_SECONDS
    try:
        if not _is_same_state(before, entry.lstat()):
            return False
        if stat.S_ISDIR(before.st_mode) or has_clear_time:
            return True
        # Look again after reading, because that takes time as well.
        return _has_same_content(entry, copied) and _is_same_state(before, entry.lstat())
    except OSError:  # Nobody can tell, so it stays.
        return False


def _is_same_state(before: os.stat_result, now: os.stat_result) -> bool:
    if not os.path.samestat(before, now) or stat.S_IFMT(before.st_mode) != stat.S_IFMT(now.st_mode):
        return False
    if stat.S_ISDIR(now.st_mode):
        return True  # Its content is checked by itself.
    if (before.st_size, before.st_mtime_ns) != (now.st_size, now.st_mtime_ns):
        return False
    # Removing one name of a file with several counts as a change of the others.
    return before.st_nlink > 1 or before.st_ctime_ns == now.st_ctime_ns


def _has_same_content(entry: Path, copied: Path) -> bool:
    if entry.is_symlink():
        return entry.readlink() == copied.readlink()
    # Something else, such as a pipe, holds nothing that could be read again.
    return not entry.is_file() or _digest(entry) == _digest(copied)


def _digest(path: Path) -> bytes:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").digest()


def _remove(entry: Path) -> None:
    if entry.is_symlink() or not entry.is_dir():
        entry.unlink()
        return
    try:
        entry.rmdir()
    except OSError as exc:
        if exc.errno not in {errno.ENOTEMPTY, errno.EEXIST}:
            raise


def _describe_rest(source: Path, copy: Path, late: Sequence[Path], problem: OSError | None) -> str:
    """Say what a move has left at its source, and what is in the copy."""
    rest = f"'{source}' could only be removed in part or not at all: {problem}."
    if problem is not None and not late:
        return f"There is a complete copy at '{copy}', but {rest}"
    if source.is_symlink() or not source.is_dir():
        return (
            f"'{source}' changed while it was copied, so it stays where it is. "
            f"'{copy}' is a copy that can be older or incomplete."
        )
    files = [entry for entry in late if entry.is_symlink() or not entry.is_dir()] or late
    names = [f"'{entry.relative_to(source).as_posix()}'" for entry in files[:_MOST_NAMED]]
    more = f" and {len(files) - _MOST_NAMED} more" if len(files) > _MOST_NAMED else ""
    end = rest if problem is not None else f"Everything else is now in '{copy}'."
    return (
        f"Something was saved or changed in '{source}' while it was copied to '{copy}'. That stays "
        f"where it is: {', '.join(names)}{more}. The copy lacks it, or can hold an older or "
        f"incomplete version of it. {end}"
    )
