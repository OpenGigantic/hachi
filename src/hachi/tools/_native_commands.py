"""Read the words of the commands that Hachi carries out itself, such as ``cp`` and ``ls``.

The permission check and the code that does the work both use this module, so a word can't be
an option for one of them and a path for the other.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from collections.abc import Sequence

_LISTING = "aAlhtrSFG1R"
_COPYING = "rRafpPvn"
_MOVING = "fvn"
_REMOVING = "rRfv"
_MAKING = "pv"
# The options that each command knows. What it can't do as asked is refused, not ignored.
_OPTIONS = {
    **dict.fromkeys(("ls", "dir"), _LISTING),
    **dict.fromkeys(("cat", "type", "touch"), ""),
    **dict.fromkeys(("cp", "copy"), _COPYING),
    **dict.fromkeys(("mv", "move"), _MOVING),
    **dict.fromkeys(("rm", "del", "erase", "rmdir", "rd"), _REMOVING),
    **dict.fromkeys(("mkdir", "md"), _MAKING),
}
_LONG_OPTIONS = {
    "--all": "a",
    "--archive": "a",
    "--force": "f",
    "--no-clobber": "n",
    "--parents": "p",
    "--recursive": "R",
    "--verbose": "v",
}
# The options of Windows commands, such as `copy /Y`.
_WINDOWS_OPTIONS = {"/s": "R", "/y": "f", "/q": "v", "/a": "a"}


class NativeCommandError(HachiError):
    """Hachi can't carry out a command as it is written. The message says why."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason, code="tools.native_command", http_status=422)


@dataclass(frozen=True, slots=True)
class NativeCall:
    """The words of a command, sorted.

    Attributes:
        operands: The words that name files and folders, exactly as they are written.
        options: The letters of its options.
    """

    operands: tuple[str, ...]
    options: frozenset[str]

    @property
    def is_recursive(self) -> bool:
        """Whether the command goes into folders."""
        return bool(self.options & {"r", "R"})


def is_native(program: str) -> bool:
    """Return whether Hachi carries out *program* itself and reads its options."""
    return program in _OPTIONS


def read_native_call(program: str, words: Sequence[str]) -> NativeCall:
    """Sort the words after *program* into options and operands.

    Raises:
        NativeCommandError: If the command has an option that Hachi can't follow.
    """
    operands: list[str] = []
    options: set[str] = set()
    for index, word in enumerate(words):
        if word == "--":
            operands.extend(words[index + 1 :])
            break
        letters = _read_option(program, word)
        if letters is None:
            operands.append(word)
        options.update(letters or ())
    return NativeCall(tuple(operands), frozenset(options))


def _read_option(program: str, word: str) -> str | None:
    """Return the letters of an option, or None for a word that isn't an option."""
    if os.name == "nt" and re.fullmatch(r"/[A-Za-z]", word):
        letters = _WINDOWS_OPTIONS.get(word.lower(), "?")
    elif word.startswith("--"):
        letters = _LONG_OPTIONS.get(word, "?")
    elif word.startswith("-") and len(word) > 1:
        letters = word[1:]
    else:
        return None
    if set(letters) <= set(_OPTIONS[program]):
        return letters
    raise NativeCommandError(
        f"Hachi can't follow the option {word} of {program}. Leave it out. "
        f"For a name that starts with a dash, write ./{word}."
    )


def resolve_operand(word: str, folder: Path) -> Path:
    """Return the absolute path that *word* names from *folder*, with every link followed."""
    return (folder / word).resolve()


def locate_entry(word: str, folder: Path) -> Path:
    """Return the absolute path of a file or a link, without following the link itself."""
    place = folder / word
    return place.resolve() if place.name in {"", ".."} else place.parent.resolve() / place.name
