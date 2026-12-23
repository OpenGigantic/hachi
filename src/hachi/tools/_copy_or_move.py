"""Copy and move files for the commands ``cp``, ``copy``, ``mv``, and ``move``.

Hachi does this itself, because Windows has no such programs and because a command must not
replace a file that nobody mentioned.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from hachi.tools._terminal_path_guard import path_operands

_MOVES = frozenset({"mv", "move"})
_FORCE = re.compile(r"-[A-Za-z]*f[A-Za-z]*|--force")


def copy_or_move(program: str, arguments: list[str], folder: Path) -> str:
    """Copy or move files, and return what the command would print.

    Either every file is copied or moved, or none is.

    Args:
        program: ``cp``, ``copy``, ``mv``, or ``move``.
        arguments: What follows it. Options other than ``-f`` have no effect.
        folder: The folder that relative paths start from.
    """
    paths = [_locate(path, folder) for path in path_operands(program, arguments)]
    *sources, target = paths or [folder]
    if not sources:
        return f"Error: {program} requires source and destination arguments."
    if len(sources) > 1 and not target.is_dir():
        return f"Error: '{target}' isn't a folder, so it can't take several files."
    is_move = program in _MOVES
    # A single folder is copied over a folder that exists, not into it.
    is_merge = not is_move and len(sources) == 1 and sources[0].is_dir()
    into = target.is_dir() and not is_merge
    pairs = [(source, target / source.name if into else target) for source in sources]
    may_replace = any(_FORCE.fullmatch(argument) for argument in arguments)
    for source, destination in pairs:
        if not source.exists():
            return f"Error: Source '{source}' does not exist."
        taken = None if may_replace else _first_taken(source, destination, is_move=is_move)
        if taken is not None:
            return (
                f"Error: '{taken}' already exists, so nothing was copied or moved. "
                "Choose another name, or use -f if the user wants to replace it."
            )
    for source, destination in pairs:
        _transfer(source, destination, is_move=is_move)
    verb = "Moved" if is_move else "Copied"
    done = "\n".join(f"{verb} '{source}' → '{destination}'" for source, destination in pairs)
    return f"--- STDOUT ---\n{done}\n\nExit Code: 0"


def _locate(path: str, folder: Path) -> Path:
    """Return the absolute path of a file or link, without following the link itself."""
    place = folder / Path(path).expanduser()
    return place.resolve() if place.name in {"", ".."} else place.parent.resolve() / place.name


def _first_taken(source: Path, destination: Path, *, is_move: bool) -> Path | None:
    """Return the first file that the transfer would replace."""
    if source.is_dir() and destination.is_dir() and not is_move:
        files = (path for path in sorted(source.rglob("*")) if not path.is_dir())
        targets = (destination / path.relative_to(source) for path in files)
        return next((path for path in targets if os.path.lexists(path)), None)
    if not os.path.lexists(destination):
        return None
    # Where upper and lower case are the same, a new spelling names the file itself.
    is_new_spelling = is_move and destination.exists() and destination.samefile(source)
    return None if is_new_spelling else destination


def _transfer(source: Path, destination: Path, *, is_move: bool) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if is_move:
        shutil.move(str(source), str(destination))
    elif source.is_dir():
        # A link stays a link, because what it points to can be outside the allowed folders.
        shutil.copytree(source, destination, symlinks=True, dirs_exist_ok=True)
    else:
        if destination.is_symlink():
            destination.unlink()
        shutil.copy2(source, destination)
