"""Find the moves that delete nothing, so that nobody has to approve them.

Hachi carries out a single ``mv`` or ``move`` itself, so it knows beforehand what goes where.
The plan that is judged here is also what is then carried out. The command isn't read again.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from hachi.core.security import command_words
from hachi.tools._copy_or_move import MOVES, Transfer, plan_transfers
from hachi.tools._native_commands import (
    locate_entry,
    names_no_entry,
    program_name,
    read_native_call,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


class FolderRules(Protocol):
    """What this module needs from a permission gate."""

    def keeps_in_folders(self, source: Path, destination: Path) -> bool:
        """Return whether a move stays in the folders that the user allowed for writing."""
        ...


def plan_plain_moves(gate: FolderRules, command: str, cwd: str) -> tuple[Transfer, ...]:
    """Return what *command* moves if that deletes nothing, or nothing for any other command.

    A move that replaces something, or that starts or ends outside the folders that the user
    allowed for writing, counts as deleting.

    Args:
        gate: The session's permission gate, which isn't asked for approval.
        command: The command line, without shell operators.
        cwd: The folder the command runs in.

    Raises:
        NativeCommandError: If the command would move nothing, such as onto an existing file.
            The message names only places in the allowed folders.
    """
    words = command_words(command)
    program = program_name(words[0]) if words else ""
    # The gate refuses a network folder before anything contacts it.
    if program not in MOVES or cwd.startswith(("\\\\", "//")):
        return ()
    folder, arguments = Path(cwd), words[1:]
    try:
        if not folder.is_dir() or not _names_allowed_places(gate, program, arguments, folder):
            return ()
        moves = plan_transfers(program, arguments, folder)
        is_plain = all(
            not move.may_replace and gate.keeps_in_folders(move.source, move.destination)
            for move in moves
        )
    except (OSError, RuntimeError, ValueError):
        return ()  # The check of the command's paths says what is wrong.
    return tuple(moves) if is_plain else ()


def _names_allowed_places(
    gate: FolderRules, program: str, arguments: Sequence[str], folder: Path
) -> bool:
    """Return whether the files could go from where they are to the last place, by the rules.

    This comes before the plan, whose errors say what is in a folder.
    """
    operands = read_native_call(program, arguments).operands
    names = operands[:-1]
    if not names or any(names_no_entry(name) for name in names):
        return False  # Such as `folder/.`, which means everything in the folder.
    target = locate_entry(operands[-1], folder)
    sources = [locate_entry(name, folder) for name in names]
    is_folder = target.is_dir()
    return all(
        gate.keeps_in_folders(source, target / source.name if is_folder else target)
        for source in sources
    )
