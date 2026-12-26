"""Tell whether a move leaves a file in the folders that Hachi may change.

Such a move deletes nothing: the file is still there, and it can go back. This judges only
the places. ``hachi.tools`` knows what a command moves, and whether it replaces something.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.core.security._blocked_folders import is_inside, is_same_or_in
from hachi.core.security._command_policy import refuse_repository_write

if TYPE_CHECKING:
    from pathlib import Path

    from hachi.core.security._permissions import FilesystemRules

# The trash of macOS, Windows, and Linux, also on other disks, and a folder that is named so.
_TRASH = re.compile(r"\.?trash(es)?(-\d+)?|\$recycle\.bin", re.IGNORECASE)


def stays_in_folders(source: Path, destination: Path, rules: FilesystemRules) -> bool:
    """Return whether a move leaves something in the folders that the user allowed for writing.

    It doesn't if it takes an allowed folder away, reaches a blocked folder or the data of a
    Git repository, ends in the trash, or moves a link that points out of the folders.

    Args:
        source: The file, folder, or link that moves. Its folder has no links in it.
        destination: The path that it gets, also without links in its folder.
        rules: The user's rules for files.
    """
    places = (source.parent, source, destination.parent, destination)
    return (
        rules.allow_write
        and all(_is_allowed(place, rules) for place in places)
        and not any(is_inside(folder, source) for folder in rules.allowed_paths)
        and not any(is_inside(place, folder) for place in places for folder in rules.blocked_paths)
        and not any(
            is_inside(folder, place)
            for place in (source, destination)
            for folder in rules.blocked_paths
        )
        and not any(
            refuse_repository_write(place, "delete")
            for place in (source, source.resolve(), destination)
        )
        and not any(_TRASH.fullmatch(part) for part in destination.parts)
    )


def _is_allowed(place: Path, rules: FilesystemRules) -> bool:
    return rules.allow_all or any(is_same_or_in(place, folder) for folder in rules.allowed_paths)
