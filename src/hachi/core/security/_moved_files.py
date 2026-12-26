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

    It doesn't if it takes away an allowed folder or a link that a rule leads through, reaches a
    blocked folder or the data of a Git repository, ends in the trash, or moves a link that
    points out of the folders, now or from its new place. Links in a folder aren't looked at.

    Args:
        source: The file, folder, or link that moves. Its folder has no links in it.
        destination: The path that it gets, also without links in its folder.
        rules: The user's rules for files.
    """
    # A relative link leads to another place from another folder.
    end = destination.parent / source.readlink() if source.is_symlink() else destination
    places = (source.parent, source, destination.parent, destination, end)
    links = [link for name in rules.names for link in _find_links(name)]
    kept = (*rules.allowed_paths, *(link.parent for link in links))
    return (
        rules.allow_write
        and all(_is_allowed(place, rules) for place in places)
        and not any(is_inside(folder, source) for folder in kept)
        and not any(is_inside(place, folder) for place in places for folder in rules.blocked_paths)
        and not any(
            is_inside(folder, place)
            for place in (source, destination, end)
            for folder in rules.blocked_paths
        )
        and not any(
            refuse_repository_write(place, "delete")
            for place in (source, source.resolve(), destination, end.resolve())
        )
        and not any(_TRASH.fullmatch(part) for part in destination.parts)
    )


def _find_links(name: Path) -> set[Path]:
    """Return every link that *name* leads through, each as the place where it is."""
    links: set[Path] = set()
    waiting = [name]
    while waiting:
        path = waiting.pop()
        for part in (path, *path.parents):
            link = part.parent.resolve() / part.name
            if link in links:
                continue
            try:
                target = link.readlink()
            except OSError:  # Not a link, or nobody can tell.
                continue
            links.add(link)
            waiting.append(link.parent / target)
    return links


def _is_allowed(place: Path, rules: FilesystemRules) -> bool:
    return rules.allow_all or any(is_same_or_in(place, folder) for folder in rules.allowed_paths)
