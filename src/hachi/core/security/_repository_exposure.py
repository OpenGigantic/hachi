"""Tell whether a Git command would show the files of a blocked folder in its repository.

Git works on the whole repository, whatever folder it runs in, so the words of a command
don't have to name the blocked folder.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.core.security._blocked_folders import NO_OVERRIDE, is_inside
from hachi.core.security._command_policy import split_command

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

_SHOW_FILES = frozenset(
    {
        "annotate",
        "archive",
        "blame",
        "cat-file",
        "checkout-index",
        "diff",
        "diff-files",
        "diff-index",
        "diff-tree",
        "difftool",
        "fast-export",
        "format-patch",
        "grep",
        "range-diff",
        "show",
        "stash",
        "whatchanged",
    }
)
_SHOW_FILES_WITH_AN_OPTION = frozenset({"commit", "log", "reflog", "rev-list", "status"})
# Options that add the text of the files to what these commands print.
_SHORT_PATCH_OPTION = re.compile(r"-[A-Za-z0-9]*[pucmvLUW].*")
_PATCH_OPTIONS = (
    "--binary",
    "--cc",
    "--color-words",
    "--diff-merges",
    "--patch",
    "--remerge-diff",
    "--unified",
    "--verbose",
    "--word-diff",
)


def repository_exposure(command: str, cwd: Path, folders: Iterable[Path]) -> str | None:
    """Return why a Git command must not run in *cwd*, or None if it may.

    Args:
        command: The command line.
        cwd: The folder the command runs in.
        folders: The folders the user blocked.
    """
    program, arguments = split_command(command)
    if program != "git" or not _shows_files(arguments):
        return None
    root = next((path for path in (cwd, *cwd.parents) if (path / ".git").exists()), cwd)
    named = [
        cwd / word for word in arguments if not word.startswith("-") and _is_folder(cwd / word)
    ]
    for folder in folders:
        if any(is_inside(folder, place) for place in (root, *named)):
            return (
                f"'{root}' contains the blocked directory '{folder}', and this command can show "
                f"its files. Commands such as git status and git log still work. {NO_OVERRIDE}"
            )
    return None


def _shows_files(arguments: Sequence[str]) -> bool:
    names = [word for word in arguments if not word.startswith("-")]
    if not names:
        return False
    options = arguments[arguments.index(names[0]) + 1 :]
    return names[0] in _SHOW_FILES or (
        names[0] in _SHOW_FILES_WITH_AN_OPTION and any(_adds_text(option) for option in options)
    )


def _adds_text(option: str) -> bool:
    """Return whether an option adds the text of files. Git takes a shortened name too."""
    if not option.startswith("--"):
        return _SHORT_PATCH_OPTION.fullmatch(option) is not None
    name = option.partition("=")[0]
    return name != "--" and any(
        name.startswith(patch) or patch.startswith(name) for patch in _PATCH_OPTIONS
    )


def _is_folder(path: Path) -> bool:
    try:
        return path.is_dir()
    except (OSError, ValueError):  # A revision or a text that can't be a name.
        return False
