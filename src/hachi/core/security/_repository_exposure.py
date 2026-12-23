"""Tell whether a Git command could show or copy the files of a blocked folder in its repository.

Git works on the whole repository, whatever folder it runs in, so the words of a command
don't have to name the blocked folder.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.core.security._blocked_folders import NO_OVERRIDE, is_inside
from hachi.core.security._command_policy import split_command

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

# The commands and options that show the names of files at most. All others are refused,
# because Git has too many ways to print or copy what it keeps to list those (BB-519).
_WITHOUT_TEXT: Mapping[str, str] = {
    "add": "-A -u --all --update",
    "branch": "-a -r -v -vv --all --list --show-current",
    "commit": "-a -am -m -q --all --allow-empty --message --quiet",
    "log": "-n --abbrev-commit --after --all --author --before --date --decorate --format --graph "
    "--grep --max-count --merges --name-only --name-status --no-merges --numstat --oneline "
    "--pretty --reverse --shortstat --since --stat --until",
    "ls-files": "",
    "remote": "-v",
    "status": "-b -s -sb -uall -uno -unormal --branch --ignored --porcelain --short "
    "--untracked-files",
    "tag": "-l --list",
}
_NUMBER = re.compile(r"-n?\d+")


def repository_exposure(command: str, cwd: Path, folders: Iterable[Path]) -> str | None:
    """Return why a Git command must not run in *cwd*, or None if it may.

    Args:
        command: The command line.
        cwd: The folder the command runs in.
        folders: The folders the user blocked.
    """
    program, arguments = split_command(command)
    if program != "git" or _shows_names_at_most(arguments):
        return None
    root = next((path for path in (cwd, *cwd.parents) if (path / ".git").exists()), cwd)
    named = [
        cwd / word for word in arguments if not word.startswith("-") and _is_folder(cwd / word)
    ]
    for folder in folders:
        if any(is_inside(folder, place) for place in (root, *named)):
            return (
                f"'{root}' contains the blocked directory '{folder}', and this command could show "
                "its files. Simple forms of git status, log, add, commit, branch, and tag work. "
                f"{NO_OVERRIDE}"
            )
    return None


def _shows_names_at_most(arguments: Sequence[str]) -> bool:
    if not arguments or arguments[0] == "--version":
        return True
    known = _WITHOUT_TEXT.get(arguments[0])
    if known is None:
        return False
    # Which options take the next word doesn't matter here, so no option can hide in a text.
    options = [word for word in arguments[1:] if word.startswith("-") and word[1:2] != " "]
    return all(
        option.partition("=")[0] in {"--", *known.split()}
        or (arguments[0] == "log" and _NUMBER.fullmatch(option) is not None)
        for option in options
    )


def _is_folder(path: Path) -> bool:
    try:
        return path.is_dir()
    except (OSError, ValueError):  # A revision or a text that can't be a name.
        return False
