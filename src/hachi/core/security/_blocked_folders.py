"""Tell whether a path or a command reaches a folder the user blocked.

A blocked folder stays closed even when a person approves a request, so these checks
look for every spelling of the folder that Hachi can recognize. They read a command as
text. They can't follow what an approved program does once it runs.
"""

from __future__ import annotations

import fnmatch
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.security._command_policy import command_words

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

_CASE_INSENSITIVE = sys.platform in {"darwin", "win32"}
_HOME_VARIABLES = re.compile(r"\$\{?HOME\}?(?!\w)|\$env:USERPROFILE|%USERPROFILE%", re.IGNORECASE)
_WORD_BREAKS = re.compile(r"[\s\"'`;&|()<>{},=:]+")
NO_OVERRIDE = "This restriction cannot be overridden."
_LISTING_STEMS = frozenset({"ls", "dir"})
# These go through all subfolders.
SEARCH_PROGRAMS = frozenset({"find", "tree"})
# These search the text of files, `grep` only with an option for subfolders.
_TEXT_SEARCHES = frozenset({"ack", "ag", "rg"})
_GREP = frozenset({"egrep", "fgrep", "grep", "zgrep"})
_GREP_SUBFOLDERS = re.compile(r"-\w*[rR]\w*|--(dereference-)?recursive|--directories=recurse")
_JOINED_OPTIONS = re.compile(r"-\w+")


def _fold(text: str) -> str:
    """Return *text* the way the file system compares names."""
    return text.casefold() if _CASE_INSENSITIVE else text


def is_inside(path: Path, folder: Path) -> bool:
    """Return whether *path* is *folder* or something in it. See :func:`find_folder_of`."""
    return find_folder_of(path, (folder,)) is not None


def find_folder_of(path: Path, folders: Iterable[Path]) -> Path | None:
    """Return the first of *folders* that *path* is, or is in, else None.

    A folder is recognized by its name and by its identity on disk, so another
    capitalization or a second mount point of the same folder counts as well. A folder that
    doesn't exist yet is recognized by the identity of the place where it would be.
    """
    resolved = path.resolve()
    lineage = (resolved, *resolved.parents)
    names = {_fold(str(part)) for part in lineage}
    identities: list[tuple[Path, os.stat_result]] | None = None
    for folder in folders:
        target = folder.resolve()
        if _fold(str(target)) in names:
            return folder
        if identities is None:
            identities = [(part, info) for part in lineage if (info := _stat(part)) is not None]
        found = ((place, info) for place in (target, *target.parents) if (info := _stat(place)))
        place, info = next(found, (target, None))
        if info is None:  # The folder is on a drive that isn't there.
            continue
        same = next((part for part, other in identities if os.path.samestat(other, info)), None)
        if same is not None:
            missing = [_fold(name) for name in target.relative_to(place).parts]
            below = resolved.relative_to(same).parts[: len(missing)]
            if [_fold(name) for name in below] == missing:
                return folder
    return None


def _stat(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except (OSError, ValueError):  # It doesn't exist, or it can't be a name.
        return None


def is_same_or_in(path: Path, folder: Path) -> bool:
    """Return whether *path* is certainly *folder* or something in it.

    Unlike :func:`is_inside`, which closes what looks alike, this opens another spelling only if
    the disk says that it's the same folder. A Mac can have disks that tell case apart.
    """
    resolved, target = path.resolve(), folder.resolve()
    if resolved.is_relative_to(target):
        return True
    try:
        identity = target.stat()
    except OSError:
        return False
    return any(_has_identity(part, identity) for part in (resolved, *resolved.parents))


def _has_identity(path: Path, identity: os.stat_result) -> bool:
    try:
        return os.path.samestat(path.stat(), identity)
    except OSError:
        return False


def unwrapped(command: str) -> str:
    """Return the words of *command* without quotes, operators, or program folders.

    ``bash -c '/bin/rm -rf x'`` hides ``rm -rf`` from a check that compares whole words.
    The result lists every word, and the last part of each path.
    """
    words = [word for word in _WORD_BREAKS.split(command) if word]
    return " ".join([*words, *(Path(word).name for word in words if "/" in word or "\\" in word)])


def _lists_one_folder(arguments: Sequence[str]) -> bool:
    """Return whether the command only lists names, without going into subfolders."""
    if not arguments or Path(arguments[0]).stem.lower() not in _LISTING_STEMS:
        return False
    return not any(
        flag in {"--recursive", "/s", "/S"}
        or (flag[:1] == "-" and flag[1:2] != "-" and "R" in flag)
        for flag in arguments[1:]
    )


def _starts_with_a_path(arguments: Sequence[str]) -> bool:
    """Return whether a search names where to start, and doesn't use the working folder."""
    return bool(arguments) and arguments[0][:1] not in {"", "-", "(", ")", "!", ","}


def _searches_working_folder(arguments: Sequence[str], cwd: Path) -> bool:
    """Return whether the command goes through *cwd* because it names no other folder."""
    if not arguments:
        return False
    program = Path(arguments[0]).stem.lower()
    if program in SEARCH_PROGRAMS:
        return not _starts_with_a_path(arguments[1:])
    options = [word for word in arguments[1:] if word.startswith("-")]
    if program not in _TEXT_SEARCHES and not (
        program in _GREP and any(_GREP_SUBFOLDERS.fullmatch(option) for option in options)
    ):
        return False
    words = [word for word in arguments[1:] if not word.startswith("-")]
    # The first word is the text to search for, even if a file has that name.
    return len(words) < 2 or not _stat(cwd / words[-1])


def _joined_values(words: Iterable[str]) -> list[str]:
    """Return what can be the value of the last of several short options, as in ``-aFx``."""
    return [
        word[start:]
        for word in words
        if (options := _JOINED_OPTIONS.match(word)) is not None
        for start in range(2, options.end() + 1)
        if word[start:]
    ]


def _names_folder(text: str, folder: Path) -> bool:
    """Return whether *text* spells out *folder*, in full or from the home folder."""
    spellings = [str(folder), str(folder.resolve())]
    home = Path.home()
    if folder.is_relative_to(home):
        spellings.append(f"~/{folder.relative_to(home).as_posix()}")
    return any(re.search(re.escape(_fold(item)) + r"(?![\w.-])", text) for item in spellings)


def _resolved(words: Iterable[str], cwd: Path) -> list[Path]:
    paths: list[Path] = []
    for word in words:
        try:
            paths.append((cwd / Path(word).expanduser()).resolve())
        except (OSError, RuntimeError, ValueError):  # Not a path, or an unknown user's home.
            continue
    return paths


def _wildcard_matches(words: Iterable[str], cwd: Path, folder: Path) -> bool:
    """Return whether a shell could expand a word to *folder*, its parents, or its contents."""
    for word in words:
        if not re.search(r"[*?\[]", word):
            continue
        spelled = f"{Path.home()}{word[1:]}" if word[:2] in {"~", "~/"} else word
        pattern = _fold(os.path.normpath(cwd / spelled))
        for target in {_fold(str(folder)), _fold(str(folder.resolve()))}:
            pairs = zip(Path(target).parts, Path(pattern).parts, strict=False)
            if all(fnmatch.fnmatchcase(name, part) for name, part in pairs):
                return True
    return False


def blocked_folder_exposure(command: str, cwd: Path, folders: Iterable[Path]) -> str | None:
    """Return why *command* must not run in *cwd* if it reaches a blocked folder, else None.

    A command reaches a folder when it runs inside it, names it or something in it, or
    takes a folder that contains it. Listing the names in a containing folder is fine, but
    not the names in its subfolders.
    A blocked folder that doesn't exist counts too, because a command could create it.

    Args:
        command: The command line, or the shell and the script it runs.
        cwd: The folder the command runs in.
        folders: The folders the user blocked.
    """
    expanded = _HOME_VARIABLES.sub("~", command)
    arguments = command_words(expanded) or expanded.split()
    words = [word for word in _WORD_BREAKS.split(expanded) if word.strip("/.")]
    # An argument with a space in it can be a script of its own, as after `bash -c`.
    scripts = [argument for argument in arguments if re.search(r"\s", argument)]
    upward = [word for text in scripts for word in _WORD_BREAKS.split(text) if ".." in word]
    named = _resolved([*arguments, *words, *upward], cwd)
    opened = [cwd, *named, *_resolved(_joined_values([*arguments, *words]), cwd)]
    is_search = bool(arguments) and Path(arguments[0]).stem.lower() in SEARCH_PROGRAMS
    containers = [] if _lists_one_folder(arguments) else named
    if _searches_working_folder(arguments, cwd):
        containers = [cwd, *named]
    advice = "Name a more specific path."
    if is_search:
        advice = (
            f"Name the folder right after {Path(arguments[0]).stem}, or use find_files, which "
            "leaves blocked directories out."
        )
    text = _fold(expanded)
    for folder in folders:
        is_contained = any(is_inside(folder, path) for path in containers)
        is_used = (
            _names_folder(text, folder)
            or _wildcard_matches(words, cwd, folder)
            or any(is_inside(path, folder) for path in opened)
        )
        if is_used and not (is_search and is_contained):
            return f"The command uses the blocked directory '{folder}'. {NO_OVERRIDE}"
        if is_contained:
            return (
                f"The command uses a directory that contains the blocked directory '{folder}'. "
                f"{advice} {NO_OVERRIDE}"
            )
    return None
