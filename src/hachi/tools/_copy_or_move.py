"""Copy, move, and remove files for commands such as ``cp``, ``mv``, and ``rm``.

Hachi does this itself, because Windows has no such programs and because a command must not
replace a file that nobody mentioned. Each source becomes one new entry in the target folder,
or gets the target's name. Nothing is written into a folder that exists anywhere else, and a
folder or a link is never replaced.
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import unicodedata
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.tools._native_commands import (
    NativeCall,
    NativeCommandError,
    locate_entry,
    read_native_call,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_MOVES = frozenset({"mv", "move"})
_ENDS_WITH_A_SEPARATOR = re.compile(r"[/\\]$" if os.name == "nt" else r"/$")
_NAMES_NO_FILE = re.compile(r"(^|[/\\])\.{1,2}[/\\]*$")


@dataclass(frozen=True, slots=True)
class Transfer:
    """A file or a folder, and the entry that it becomes."""

    source: Path
    destination: Path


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
    is_move = program in _MOVES
    target = locate_entry(goal, folder)
    sources = [_find_source(name, folder, is_move=is_move) for name in names]
    if is_move and len(sources) == 1 and _is_new_spelling(sources[0], target):
        return [Transfer(sources[0], target)]
    if target.is_dir():
        unnamed = next((name for name in names if _NAMES_NO_FILE.search(name)), None)
        if unnamed is not None:
            raise NativeCommandError(f"'{unnamed}' has no name in '{target}'. Name the files.")
        transfers = [Transfer(source, target.resolve() / source.name) for source in sources]
    elif len(sources) > 1 or _ENDS_WITH_A_SEPARATOR.search(goal):
        raise NativeCommandError(f"'{target}' isn't a folder.")
    else:
        transfers = [Transfer(sources[0], target)]
    _check_sources(sources, is_move=is_move)
    _check_destinations(transfers, may_replace="f" in call.options)
    return transfers


def copy_or_move(program: str, words: Sequence[str], folder: Path) -> str:
    """Copy or move files, and return what the command would print.

    Every problem that can be seen beforehand stops the command before the first file. If the
    disk fails later, the error says what was done.

    Raises:
        NativeCommandError: If nothing or not everything was copied or moved.
    """
    is_move = program in _MOVES
    done: list[str] = []
    for transfer in plan_transfers(program, words, folder):
        try:
            transfer.destination.parent.mkdir(parents=True, exist_ok=True)
            if is_move:
                _move(transfer)
            else:
                _copy(transfer, follow=True)
        except OSError as exc:
            before = f" Done before that:\n{chr(10).join(done)}" if done else ""
            raise NativeCommandError(f"{_explain(exc)}.{before}") from exc
        verb = "Moved" if is_move else "Copied"
        done.append(f"{verb} '{transfer.source}' → '{transfer.destination}'")
    return "--- STDOUT ---\n" + "\n".join(done) + "\n\nExit Code: 0"


def _explain(exc: OSError) -> str:
    """Return the first problem of a folder's copy, which can hold one for each file."""
    problems = exc.args[0] if isinstance(exc, shutil.Error) and exc.args else None
    if isinstance(problems, list) and problems:
        source, _partial, reason = problems[0]
        return f"'{source}' and {len(problems) - 1} more can't be copied: {reason}"
    return str(exc)


def remove_entries(program: str, call: NativeCall, folder: Path) -> str:
    """Remove files, links, and folders, and return what the command would print.

    A link is removed itself, and what it points to stays (BB-490).

    Raises:
        NativeCommandError: If an operand can't be removed. The operands before it are gone.
    """
    if not call.operands:
        raise NativeCommandError(f"{program} requires at least one argument.")
    only_folders = program in {"rmdir", "rd"}
    removed: list[str] = []
    for word in call.operands:
        path = locate_entry(word, folder)
        is_folder = path.is_dir() and not path.is_symlink()
        if not os.path.lexists(path) or (only_folders and not is_folder):
            raise NativeCommandError(
                f"'{path}' isn't a folder." if only_folders else f"'{path}' does not exist."
            )
        if is_folder and only_folders and not call.is_recursive:
            path.rmdir()
        elif is_folder and not call.is_recursive:
            raise NativeCommandError(f"'{path}' is a directory (use -r to remove dirs).")
        else:
            _remove(path)
        removed.append(str(path))
    return f"--- STDOUT ---\nRemoved: {', '.join(removed)}\n\nExit Code: 0"


def _find_source(name: str, folder: Path, *, is_move: bool) -> Path:
    source = locate_entry(name, folder)
    if is_move and _NAMES_NO_FILE.search(name):
        raise NativeCommandError(f"'{name}' can't be moved. Name the folder.")
    # A link that leads nowhere can be moved, but there is nothing to copy.
    if not (os.path.lexists(source) if is_move else source.exists()):
        raise NativeCommandError(f"Source '{source}' does not exist.")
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
    return any(parent.exists() and parent.samefile(folder) for parent in path.parents)


def _check_sources(sources: list[Path], *, is_move: bool) -> None:
    if not is_move:
        return
    for source in sources:
        around = [other for other in sources if other != source and _is_within(source, other)]
        if around:
            raise NativeCommandError(f"'{source}' is in '{around[0]}', which moves as well.")


def _check_destinations(transfers: list[Transfer], *, may_replace: bool) -> None:
    """Raise if one transfer would destroy a file, the result of another, or itself."""
    names: set[str] = set()
    for source, destination in ((item.source, item.destination) for item in transfers):
        if source.is_dir() and _is_within(destination, source):
            raise NativeCommandError(f"'{source}' can't go into itself.")
        if _fold(destination.name) in names:
            raise NativeCommandError(f"Two files would become '{destination}'. Nothing was done.")
        names.add(_fold(destination.name))
        if not os.path.lexists(destination):
            continue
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


def _move(transfer: Transfer) -> None:
    try:
        transfer.source.replace(transfer.destination)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        _copy(transfer, follow=False)
        _remove(transfer.source)


def _copy(transfer: Transfer, *, follow: bool) -> None:
    """Copy under another name first, so that a failure leaves no half of a file or folder.

    Args:
        transfer: What to copy, and where.
        follow: Whether a link that the command names is copied as the file it points to.
            The links in a folder stay links, because they can point to places that the
            command didn't name.
    """
    source, destination = transfer.source, transfer.destination
    partial = destination.with_name(f".{uuid.uuid4().hex}.partial")
    try:
        if source.is_dir() and (follow or not source.is_symlink()):
            shutil.copytree(source, partial, symlinks=True)
        else:
            shutil.copy2(source, partial, follow_symlinks=follow)
        partial.replace(destination)
    finally:
        if os.path.lexists(partial):
            _remove(partial)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()
