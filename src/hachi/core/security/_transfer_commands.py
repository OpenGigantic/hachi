"""The commands that copy or move files, which Hachi carries out itself."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.security._blocked_folders import blocked_folder_exposure
from hachi.core.security._command_policy import split_command

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

# Two names for the same thing, so allowing one allows the other.
SAME_COMMAND = {"cp": "copy", "mv": "move"}
_PROGRAMS = frozenset({*SAME_COMMAND, *SAME_COMMAND.values()})


def transfer_exposure(command: str, cwd: Path, folders: Iterable[Path]) -> str | None:
    """Return why a copy or a move must not run, or None if it may or if it is neither.

    It can be on the list of allowed commands, and could still create a blocked folder that
    doesn't exist yet, such as ``~/.ssh`` (BB-484).

    Args:
        command: The command line.
        cwd: The folder the command runs in.
        folders: The folders the user blocked.
    """
    program, _arguments = split_command(command)
    return blocked_folder_exposure(command, cwd, folders) if program in _PROGRAMS else None
