"""Take back a change of a file, after the person agreed to exactly that one."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.storage import FileBusyError, NoChangeError

if TYPE_CHECKING:
    from pathlib import Path

    from hachi.core.security import ToolAccess
    from hachi.core.storage import CheckpointManager, FileChange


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
