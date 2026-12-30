"""The commands that copy, move, or search files on the list of allowed commands."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.security._blocked_folders import SEARCH_PROGRAMS, blocked_folder_exposure
from hachi.core.security._command_policy import split_command

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

# Two names for the same thing, so a rule for one holds for the other.
SAME_COMMAND = {"cp": "copy", "copy": "cp", "mv": "move", "move": "mv"}


def transfer_exposure(command: str, cwd: Path, folders: Iterable[Path]) -> str | None:
    """Return why a copy, a move, or a search must not run, or None if it may or is none of them.

    It can be on the list of allowed commands. A copy could still create a blocked folder that
    doesn't exist yet, such as ``~/.ssh`` (BB-484), and a search could list one (BB-515).

    Args:
        command: The command line.
        cwd: The folder the command runs in.
        folders: The folders the user blocked.
    """
    program, _arguments = split_command(command)
    if program not in SAME_COMMAND.keys() | SEARCH_PROGRAMS:
        return None
    return blocked_folder_exposure(command, cwd, folders)


def other_name(command: str) -> str:
    """Return *command* with the other name of its program, or an empty text if it has none."""
    program, arguments = split_command(command)
    return " ".join([SAME_COMMAND[program], *arguments]) if program in SAME_COMMAND else ""
