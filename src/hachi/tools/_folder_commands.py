"""The commands that list, show, create, and remove files and folders.

Hachi carries them out itself, because Windows has no such programs. A command with several
names is checked completely before it changes anything.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from hachi.tools._copy_or_move import copy_or_move, remove_entry
from hachi.tools._native_commands import (
    NativeCall,
    NativeCommandError,
    find_entry,
    names_no_entry,
    new_entry,
    read_native_call,
    resolve_operand,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

_MOST_LISTED = 200
_LONG_LISTING = frozenset("ltS")
_REMOVES_FOLDERS = frozenset({"rmdir", "rd"})


def run_native(program: str, words: Sequence[str], folder: Path) -> str:
    """Carry out a command that Hachi knows, and return its output.

    Args:
        program: The command's name, such as ``ls``.
        words: What follows it.
        folder: The folder that relative paths start from.

    Raises:
        NativeCommandError: If the command can't be carried out completely. The message says
            what was done.
        OSError: If the disk refuses something.
    """
    if program in {"cp", "copy", "mv", "move"}:
        return copy_or_move(program, words, folder)
    call = read_native_call(program, words)
    if program in {"ls", "dir"}:
        return _succeed(_list(call, folder))
    if not call.operands:
        raise NativeCommandError(f"{program} requires at least one name.")
    if program in {"cat", "type"}:
        return _succeed("".join(_show(word, folder) for word in call.operands))
    if program in {"mkdir", "md"}:
        return _succeed(_make_folders(call, folder))
    if program == "touch":
        return _succeed(_touch(call, folder))
    return _succeed(_remove(program, call, folder))


def _succeed(output: str) -> str:
    return f"--- STDOUT ---\n{output}\n\nExit Code: 0"


def format_listing(folder: Path, options: frozenset[str] = frozenset()) -> str:
    """Return what is in *folder*, folders first unless *options* ask for another order.

    Args:
        folder: The folder to list.
        options: The letters of the options of ``ls``: ``l``, ``t``, ``S``, and ``r``.

    Raises:
        OSError: If the folder can't be opened.
    """
    entries = sorted(folder.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
    if "S" in options:
        entries.sort(key=lambda item: item.lstat().st_size if item.is_file() else -1, reverse=True)
    if "t" in options:
        entries.sort(key=lambda item: item.lstat().st_mtime, reverse=True)
    if "r" in options:
        entries.reverse()
    is_long = bool(options & _LONG_LISTING)
    lines = [f"Directory listing for '{folder}':"]
    lines += [f"- {_describe(item, is_long=is_long)}" for item in entries[:_MOST_LISTED]]
    if not entries:
        lines.append("(empty)")
    if len(entries) > _MOST_LISTED:
        lines.append(f"... and {len(entries) - _MOST_LISTED} more entries")
    return "\n".join(lines)


def _describe(item: Path, *, is_long: bool) -> str:
    name = f"{item.name}/" if item.is_dir() else item.name
    if not is_long:
        return name
    info = item.lstat()
    changed = datetime.fromtimestamp(info.st_mtime).astimezone().strftime("%Y-%m-%d %H:%M")
    size = "" if item.is_dir() else f"{info.st_size:,} bytes, "
    return f"{name} ({size}changed {changed})"


def _list(call: NativeCall, folder: Path) -> str:
    if "R" in call.options:
        raise NativeCommandError("ls shows one folder at a time. Use find for the rest.")
    places = [find_entry(word, folder).resolve() for word in call.operands] or [folder]
    is_long = bool(call.options & _LONG_LISTING)
    return "\n".join(
        format_listing(place, call.options) if place.is_dir() else _describe(place, is_long=is_long)
        for place in places
    )


def _show(word: str, folder: Path) -> str:
    path = find_entry(word, folder).resolve()
    if not path.is_file():
        kind = "a folder. Use ls" if path.is_dir() else "not a regular file"
        raise NativeCommandError(f"'{path}' is {kind}.")
    return path.read_text(encoding="utf-8", errors="replace")


def _apply(paths: Sequence[Path], change: Callable[[Path], None], verb: str) -> str:
    """Change each path, and return the line that says so. An error names those before it."""
    done: list[str] = []
    for path in paths:
        try:
            change(path)
        except OSError as exc:
            before = f" {verb} before that: {', '.join(done)}." if done else ""
            raise NativeCommandError(f"'{path}': {exc}.{before}") from exc
        done.append(str(path))
    return f"{verb}: {', '.join(done)}" if done else ""


def _make_folders(call: NativeCall, folder: Path) -> str:
    paths = [new_entry(word, folder).resolve() for word in call.operands]
    taken = next((path for path in paths if path.exists() and not path.is_dir()), None)
    if taken is not None:
        raise NativeCommandError(f"'{taken}' already exists and isn't a folder.")
    there = [path for path in paths if path.is_dir()]
    new = [path for path in paths if path not in there]
    lines = [
        _apply(new, lambda path: path.mkdir(parents=True, exist_ok=True), "Created"),
        f"Already there: {', '.join(map(str, there))}" if there else "",
    ]
    return "\n".join(line for line in lines if line)


def _touch(call: NativeCall, folder: Path) -> str:
    for word in call.operands:
        new_entry(word, folder)

    def _change(path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    return _apply([resolve_operand(word, folder) for word in call.operands], _change, "Touched")


def _remove(program: str, call: NativeCall, folder: Path) -> str:
    """Remove files, links, and folders. What a link points to stays (BB-490)."""
    unnamed = next((word for word in call.operands if names_no_entry(word)), None)
    if unnamed is not None:
        raise NativeCommandError(f"'{unnamed}' can't be removed. Name the folder.")
    paths: list[Path] = []
    for word in call.operands:
        try:
            paths.append(find_entry(word, folder))
        except NativeCommandError:
            if "f" not in call.options:
                raise
    for path in paths:
        _check_removal(path, only_folders=program in _REMOVES_FOLDERS, call=call)
    return _apply(paths, remove_entry, "Removed") or "Nothing to remove."


def _check_removal(path: Path, *, only_folders: bool, call: NativeCall) -> None:
    is_folder = path.is_dir() and not path.is_symlink()
    if only_folders and not is_folder:
        raise NativeCommandError(f"'{path}' isn't a folder.")
    if not is_folder or call.is_recursive:
        return
    if not only_folders:
        raise NativeCommandError(f"'{path}' is a directory (use -r to remove dirs).")
    if any(path.iterdir()):
        raise NativeCommandError(f"'{path}' isn't empty.")
