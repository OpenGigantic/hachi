"""Copy and move files for the commands ``cp``, ``copy``, ``mv``, and ``move``.

Hachi does this itself, because Windows has no such programs and because a command must not
replace a file that nobody mentioned. Each source becomes one new entry in the target folder,
or gets the target's name. Nothing is written into a folder that exists anywhere else, and a
folder or a link is never replaced.
"""

from __future__ import annotations

import errno
import os
import shutil
import stat
import sys
import unicodedata
import uuid
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.security import run_contained
from hachi.core.storage import FileBusyError, hold_files
from hachi.tools._native_commands import (
    NativeCommandError,
    find_entry,
    names_no_entry,
    new_entry,
    read_native_call,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

MOVES = frozenset({"mv", "move"})
_MOST_SECONDS = 3_600


@dataclass(frozen=True, slots=True)
class Transfer:
    """A file or a folder, and the entry that it becomes.

    Attributes:
        source: What is copied or moved.
        destination: The path that it gets.
        may_replace: Whether something else at that path was seen, and may go.
    """

    source: Path
    destination: Path
    may_replace: bool = False


def plan_transfers(program: str, words: Sequence[str], folder: Path) -> list[Transfer]:
    """Return what a command would copy or move, without changing anything.

    Args:
        program: ``cp``, ``copy``, ``mv``, or ``move``.
        words: What follows it.
        folder: The folder that relative paths start from.

    Raises:
        NativeCommandError: If the command can't be carried out without losing a file, or
            isn't clear.
    """
    call = read_native_call(program, words)
    if len(call.operands) < 2:
        raise NativeCommandError(f"{program} requires source and destination arguments.")
    *names, goal = call.operands
    is_move = program in MOVES
    sources = [_find_source(name, folder, is_move=is_move) for name in names]
    target = new_entry(goal, folder)
    if is_move and len(sources) == 1 and _is_new_spelling(sources[0], target):
        return [Transfer(sources[0], target)]
    needs_folder = goal.endswith(("/", "\\"))
    # As with the real `mv`, a folder can get a name that is written with a slash at its end.
    is_folder_move = is_move and sources[0].is_dir() and not sources[0].is_symlink()
    if target.is_dir():
        unnamed = next((name for name in names if names_no_entry(name)), None)
        if unnamed is not None:
            raise NativeCommandError(f"'{unnamed}' has no name in '{target}'. Name the files.")
        pairs = [(source, target.resolve() / source.name) for source in sources]
    elif len(sources) > 1 or names_no_entry(goal) or (needs_folder and not is_folder_move):
        raise NativeCommandError(f"'{target}' isn't a folder.")
    else:
        pairs = [(sources[0], target)]
    _check_sources(sources, is_move=is_move)
    return _check_destinations(pairs, may_replace=call.may_replace)


def copy_or_move(program: str, words: Sequence[str], folder: Path) -> str:
    """Copy or move files, and return what the command would print.

    Every problem that can be seen beforehand stops the command before the first file. If the
    disk fails later, the error says what was done.

    Raises:
        NativeCommandError: If nothing or not everything was copied or moved.
    """
    return carry_out(plan_transfers(program, words, folder), is_move=program in MOVES)


def carry_out(transfers: Sequence[Transfer], *, is_move: bool) -> str:
    """Copy or move files as planned, and return what the command would print.

    Raises:
        NativeCommandError: If nothing or not everything was copied or moved. The message says
            what was done.
    """
    done: list[str] = []
    for transfer in transfers:
        try:
            with hold_files(transfer.source, transfer.destination):
                if is_move:
                    _check_folders(transfer)
                with _new_folders(transfer.destination):
                    if is_move:
                        _move(transfer)
                    else:
                        _copy(transfer, follow=True)
        except (OSError, NativeCommandError, FileBusyError) as exc:
            before = f" Done before that:\n{chr(10).join(done)}" if done else ""
            raise NativeCommandError(f"{_explain(exc)}{before}") from exc
        verb = "Moved" if is_move else "Copied"
        done.append(f"{verb} '{transfer.source}' → '{transfer.destination}'")
    return "--- STDOUT ---\n" + "\n".join(done) + "\n\nExit Code: 0"


@contextmanager
def _new_folders(path: Path) -> Iterator[None]:
    """Create the missing folders above *path*, and remove them again if nothing gets there."""
    missing = [folder for folder in path.parents if not os.path.lexists(folder)]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        yield
    finally:
        if not os.path.lexists(path):
            with suppress(OSError):  # Another program can already keep something there.
                for folder in missing:
                    folder.rmdir()


def _explain(exc: Exception) -> str:
    """Return the first problem of a folder's copy, which can hold one for each file."""
    problems = exc.args[0] if isinstance(exc, shutil.Error) and exc.args else None
    if isinstance(problems, list) and problems:
        source, _partial, reason = problems[0]
        return f"'{source}' and {len(problems) - 1} more can't be copied: {reason}."
    return f"{exc}." if isinstance(exc, OSError) else str(exc)


def _find_source(name: str, folder: Path, *, is_move: bool) -> Path:
    if is_move and names_no_entry(name):
        raise NativeCommandError(f"'{name}' can't be moved. Name the folder.")
    source = find_entry(name, folder)
    # A link that leads nowhere can be moved, but there is nothing to copy.
    if not is_move and not source.exists():
        raise NativeCommandError(f"The link '{source}' leads nowhere.")
    return source


def _fold(name: str) -> str:
    """Return *name* the way that a file system may compare it."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def _is_new_spelling(source: Path, target: Path) -> bool:
    """Return whether *target* is another spelling of the name of *source* itself."""
    return (
        source.name != target.name
        and _fold(source.name) == _fold(target.name)
        and os.path.lexists(target)
        and os.path.samestat(source.lstat(), target.lstat())
        and source.parent.samefile(target.parent)
    )


def _is_within(path: Path, folder: Path) -> bool:
    """Return whether *path* would be somewhere in *folder*, in any spelling."""
    if not folder.exists():
        return False  # A link that leads nowhere holds nothing.
    return any(parent.exists() and parent.samefile(folder) for parent in path.parents)


def _check_sources(sources: list[Path], *, is_move: bool) -> None:
    if not is_move:
        return
    for source in sources:
        around = [other for other in sources if other != source and _is_within(source, other)]
        if around:
            raise NativeCommandError(f"'{source}' is in '{around[0]}', which moves as well.")


def _check_destinations(pairs: list[tuple[Path, Path]], *, may_replace: bool) -> list[Transfer]:
    """Refuse a transfer that would destroy a file, the result of another, or itself."""
    transfers: list[Transfer] = []
    names: set[str] = set()
    for source, destination in pairs:
        if source.is_dir() and _is_within(destination, source):
            raise NativeCommandError(f"'{source}' can't go into itself.")
        if _fold(destination.name) in names:
            raise NativeCommandError(f"Two files would become '{destination}'. Nothing was done.")
        names.add(_fold(destination.name))
        is_taken = os.path.lexists(destination)
        if is_taken:
            _check_replacing(source, destination, may_replace=may_replace)
        transfers.append(Transfer(source, destination, may_replace=is_taken))
    return transfers


def _check_replacing(source: Path, destination: Path, *, may_replace: bool) -> None:
    if not may_replace:
        raise NativeCommandError(
            f"'{destination}' already exists, so nothing was copied or moved. "
            "Choose another name, or use -f if the user wants to replace it."
        )
    if destination.is_symlink() or not destination.is_file() or source.is_dir():
        raise NativeCommandError(
            f"'{destination}' already exists. Only a file can replace a file, and a folder "
            "or a link is never replaced. Choose another name."
        )
    if source.exists() and source.samefile(destination):
        raise NativeCommandError(f"'{source}' and '{destination}' are the same file.")


def _rename(current: Path, transfer: Transfer) -> None:
    """Give *current* the name in *transfer*, unless something new has taken it."""
    is_free = transfer.may_replace or not os.path.lexists(transfer.destination)
    if not is_free and not _is_new_spelling(transfer.source, transfer.destination):
        raise NativeCommandError(
            f"'{transfer.destination}' was created by another program in the meantime, so "
            f"'{transfer.source}' was left as it is."
        )
    current.replace(transfer.destination)


def _check_folders(transfer: Transfer) -> None:
    """Refuse a move if one of its folders became a link after the plan, and leads elsewhere."""
    for folder in (transfer.source.parent, transfer.destination.parent):
        if folder.resolve() != folder:
            raise NativeCommandError(
                f"'{folder}' became a link in the meantime, so '{transfer.source}' was left as "
                "it is."
            )


def _move(transfer: Transfer) -> None:
    try:
        _rename(transfer.source, transfer)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    _copy(transfer, follow=False)
    try:
        remove_entry(transfer.source)
    except OSError as exc:
        raise NativeCommandError(
            f"There is a complete copy at '{transfer.destination}', but '{transfer.source}' "
            f"could only be removed in part or not at all: {exc}."
        ) from exc


def _copy(transfer: Transfer, *, follow: bool) -> None:
    """Copy under another name first, so that a failure leaves no half of a file or folder.

    Args:
        transfer: What to copy, and where.
        follow: Whether a link that the command names is copied as the file it points to.
            The links in a folder stay links, because they can point to places that the
            command didn't name.
    """
    destination = transfer.destination
    partial = destination.with_name(f".{uuid.uuid4().hex}.partial")
    try:
        copy_data(transfer.source, partial, follow=follow)
        lock = _unlock(partial)
        if follow and transfer.may_replace:  # A script stays one, as with the real `cp`.
            partial.chmod(stat.S_IMODE(destination.stat().st_mode))
        _rename(partial, transfer)
        if lock and not follow:
            _set_flags(destination, lock)
    finally:
        if os.path.lexists(partial):
            _discard(partial)


def copy_data(source: Path, target: Path, *, follow: bool) -> None:
    """Copy a file or a folder with everything that belongs to it to a path that is free.

    Args:
        source: What to copy.
        target: The path of the copy.
        follow: Whether to copy what *source* points to if it's a link.

    Raises:
        OSError: If not everything could be copied.
    """
    if sys.platform == "darwin":
        # shutil leaves out Finder tags, resource forks, and the mark of a downloaded file.
        argv = ["/bin/cp", "-Rp", "-H" if follow else "-P", str(source), str(target)]
        result = run_contained(argv, cwd=source.parent, timeout=_MOST_SECONDS)
        if result.timed_out or result.returncode != 0:
            problem = next(iter(result.stderr.strip().splitlines()), "it took too long")
            raise OSError(problem.removeprefix("cp: ").replace(str(target), "the copy"))
    elif source.is_dir() and (follow or not source.is_symlink()):
        shutil.copytree(source, target, symlinks=True)
    else:
        shutil.copy2(source, target, follow_symlinks=follow)


def _set_flags(path: Path, flags: int) -> None:
    if sys.platform == "darwin":
        os.chflags(path, flags, follow_symlinks=False)


def _unlock(path: Path) -> int:
    """Remove the lock that Finder can set, and return the flags that *path* had, or 0."""
    flags = int(getattr(path.lstat(), "st_flags", 0))
    locks = stat.UF_IMMUTABLE | stat.UF_APPEND
    if not flags & locks:
        return 0
    _set_flags(path, flags & ~locks)
    return flags


def _discard(partial: Path) -> None:
    """Remove an unfinished copy, with its locked and read-only parts."""

    def _open(path: Path) -> None:
        _unlock(path)
        if not path.is_symlink():
            path.chmod(stat.S_IRWXU)

    _open(partial)
    for place, folders, files in os.walk(partial):
        for name in (*folders, *files):
            _open(Path(place, name))
    remove_entry(partial)


def remove_entry(path: Path) -> None:
    """Remove a file, a link, or a folder with everything in it. A link's target stays."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()
