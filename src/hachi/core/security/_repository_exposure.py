"""Tell which Git commands can run in a repository that contains a blocked folder.

Git works on the whole repository, whatever folder it runs in, so the words of a command
don't have to name the blocked folder.

This makes it unlikely that a blocked file is shown by accident. It can't close what a history,
a clone, or another copy of a repository already holds in a folder that isn't blocked.
"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING

from hachi.core.security._blocked_folders import is_inside

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

# The commands and options that show the names of files at most. All others are refused,
# because Git has too many ways to print or copy what it keeps to list those (BB-519).
_WITHOUT_TEXT: Mapping[str, str] = {
    "add": "-n -v --dry-run --verbose",
    "branch": "-a -r -v -vv --all --list --show-current",
    "commit": "-m -q -qm --allow-empty --message --quiet",
    "log": "-n -z --abbrev-commit --after --all --author --before --committer --date --decorate "
    "--first-parent --follow --format --graph --grep --max-count --merges --name-only "
    "--name-status --no-merges --numstat --oneline --pretty --reverse --shortstat --since --stat "
    "--until",
    "ls-files": "-c -d -m -o --cached --deleted --exclude-standard --modified --others",
    "remote": "-v",
    "rev-parse": "--abbrev-ref --git-dir --is-inside-work-tree --short --show-toplevel --verify",
    "status": "-b -s -sb -uall -uno -unormal -z --branch --ignored --porcelain --short "
    "--untracked-files",
    "tag": "-l --list",
    "version": "",
}
_NUMBER = re.compile(r"-n?\d+")
# Git reads these as patterns, and a pattern can match a blocked file.
_PATTERN = re.compile(r"^:|[*?\[]" if os.sep == "\\" else r"^:|[*?\[\\]")


def is_harmless_git_command(arguments: Sequence[str], cwd: Path, folders: Iterable[Path]) -> bool:
    """Return whether Git shows and stores no text of a blocked file with these words after it.

    Args:
        arguments: The words after ``git``.
        cwd: The folder it would run in.
        folders: The folders the user blocked.
    """
    return _shows_names_at_most(arguments) and _stores_named_files_only(arguments, cwd, folders)


def _stores_named_files_only(arguments: Sequence[str], cwd: Path, folders: Iterable[Path]) -> bool:
    words = [word for word in arguments if word != "--no-pager"]
    if not words or words[0] not in {"add", "commit"}:
        return True
    rest = iter(words[1:])
    names: list[str] = []
    for word in rest:
        if words[0] == "commit" and word in {"-m", "-qm", "--message"}:
            next(rest, None)  # The message.
        elif not word.startswith("-"):
            names.append(word)
    return not any(_PATTERN.search(name) for name in names) and (
        blocked_folder_in([cwd / name for name in names], folders) is None
    )


def _shows_names_at_most(arguments: Sequence[str]) -> bool:
    words = arguments[1:] if arguments[:1] in (["--no-pager"], ["-P"]) else arguments
    if not words or words[0] == "--version":
        return True
    known = _WITHOUT_TEXT.get(words[0])
    if known is None:
        return False
    # Which options take the next word doesn't matter here, so no option can hide in a text.
    options = [word for word in words[1:] if word.startswith("-") and word[1:2] != " "]
    return all(
        option.partition("=")[0] in {"--", *known.split()}
        or (words[0] == "log" and _NUMBER.fullmatch(option) is not None)
        for option in options
    )


def blocked_folder_in(places: Iterable[Path], folders: Iterable[Path]) -> str | None:
    """Say which of *places* contains a blocked folder or is in one, or return None.

    Args:
        places: The working folders of each repository that the command can use.
        folders: The folders the user blocked.
    """
    blocked = tuple(folders)
    for place in places:
        for folder in blocked:
            if is_inside(folder, place):
                return f"'{place}' contains the blocked directory '{folder}'"
            if is_inside(place, folder):
                return f"'{place}' is in the blocked directory '{folder}'"
    return None
