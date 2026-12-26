"""Take back a change of a file, after the person agreed to exactly that one."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from hachi.core.storage import FileBusyError, NoChangeError

if TYPE_CHECKING:
    from pathlib import Path

    from hachi.core.security import ToolAccess
    from hachi.core.storage import CheckpointManager, FileChange

logger = logging.getLogger(__name__)


def take_snapshot(checkpoints: CheckpointManager | None, path: Path, label: str) -> str | None:
    """Keep the file as it is before a tool changes it, or return why that failed.

    A failed checkpoint must NOT be silently ignored. If we cannot take a snapshot, we refuse
    the destructive write so that rollback remains possible. Only skip the snapshot when
    checkpoints is None (not registered).
    """
    if checkpoints is None:
        return None
    try:
        checkpoints.snapshot(path, label=label)
    except Exception as exc:
        return (
            f"Write aborted: Could not create a rollback checkpoint for '{path}': "
            f"{exc}. The file has NOT been modified. "
            "Resolve the checkpoint storage issue and retry."
        )
    return None


def note_result(checkpoints: CheckpointManager | None, path: Path) -> None:
    """Remember what a tool left in a file, so that an undo doesn't lose what comes later."""
    if checkpoints is None:
        return
    try:
        checkpoints.note_result(path)
    except OSError:
        logger.warning("Couldn't note the result of a change, so its undo won't check it.")


def undo_change(checkpoints: CheckpointManager, access: ToolAccess, file: Path | None) -> str:
    """Take back the newest change that the chat made, and return what happened.

    Args:
        checkpoints: The changes that the chat can take back.
        access: Asks the person, who sees the file and what happens to it.
        file: The file whose newest change to take back, or None for any file.
    """
    try:
        change = checkpoints.find_change(file)
        refusal = access.undo_refusal(_describe(change), removes_file=not change.file_existed)
        if refusal is not None:
            return refusal
        try:
            checkpoints.take_back(change)
        except OSError as exc:
            return (
                f"Error: {exc}. The undo didn't finish, and '{change.path}' may be incomplete "
                "now. It can be repeated once the cause is fixed."
            )
    except (NoChangeError, FileBusyError) as exc:
        return str(exc)
    except OSError as exc:
        return f"Error: {exc}. Nothing was rolled back."
    if change.file_existed:
        return f"Restored previous version of {change.path}."
    return f"Removed {change.path} (it did not exist before the change)."


def _describe(change: FileChange) -> str:
    """Say in one line what an undo of *change* does. Odd characters in the name are escaped."""
    when = f"the change of {change.changed_at.astimezone():%Y-%m-%d %H:%M}"
    origin = "" if change.has_known_chat else " It isn't known which chat made that change."
    if change.file_existed:
        return f"Restore {change.path!r} to what it was before {when}.{origin}"
    return f"Remove {change.path!r}, which didn't exist before {when}.{origin}"
