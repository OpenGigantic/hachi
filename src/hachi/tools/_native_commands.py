"""Read the words of the commands that Hachi carries out itself, such as ``cp`` and ``ls``.

The permission check and the code that does the work both use this module, so a word can't be
an option for one of them and a path for the other.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.errors import HachiError
from hachi.core.security import command_words
from hachi.tools._file_tool_hints import suggest_file_tool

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
    **dict.fromkeys(("head", "tail"), "qvnc"),
    **dict.fromkeys(("cp", "copy"), _COPYING),
    **dict.fromkeys(("mv", "move"), _MOVING),
    **dict.fromkeys(("rm", "del", "erase", "rmdir", "rd"), _REMOVING),
    **dict.fromkeys(("mkdir", "md"), _MAKING),
}
_LONG_OPTIONS = {
    "--all": "a",
    "--archive": "a",
    "--bytes": "c",
    "--force": "f",
    "--lines": "n",
    "--no-clobber": "n",
    "--parents": "p",
    "--quiet": "q",
    "--recursive": "R",
    "--verbose": "v",
}
# The options of these programs that take a number.
_COUNTED = {"head": "nc", "tail": "nc"}
_NUMBER_FOLLOWS = frozenset({"-n", "-c", "--lines", "--bytes"})
_COUNT = re.compile(r"\+?\d+")
# What only a shell understands. Commands run without one.
_SHELL_OPERATORS: tuple[str, ...] = ("&&", "||", "|", ";", "`", "$(", ">", "<")
if os.name == "nt":
    _SHELL_OPERATORS += ("^", "%")  # cmd.exe reads these when it starts a `.cmd` file.
# A command that only goes into a folder first, and one that only hides its errors.
_ENTERS_A_FOLDER = re.compile(r"\s*cd\b[^&|;<>]*(?:&&|;)[^&|;<>]+")
_HIDES_ERRORS = re.compile(r"[^&|;<>]+\b2>\s*(?:/dev/null|&1)\s*")
# Programs that are often installed under one of two names.
_OTHER_NAMES = {"python": "python3", "python3": "python", "pip": "pip3", "pip3": "pip"}
_LONE_AMPERSAND = re.compile(r"(?:^|\s)&(?:\s|$)|&$")
_QUOTED = re.compile(
    r""""[^"]*"|'[^']*'""" if os.name == "nt" else r"""\\.|'[^']*'|"(?:\\.|[^"\\])*\""""
)
_VARIABLE = re.compile(r"(?:^|[/\\])\$(?:\{[A-Za-z_]\w*\}|[A-Z_][A-Z0-9_]+)")
_SEPARATORS = ("/", "\\") if os.name == "nt" else "/"
_BRACES = re.compile(r"\{[^{}]*,[^{}]*\}")
_NAMES_NO_ENTRY = re.compile(r"(?:^|[/\\])\.{1,2}[/\\]*$")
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
        count: The option that says how much to show, with its number, such as ``("n", "5")``.
    """

    operands: tuple[str, ...]
    options: frozenset[str]
    count: tuple[str, str] | None = None

    @property
    def is_recursive(self) -> bool:
        """Whether the command goes into folders."""
        return bool(self.options & {"r", "R"})

    @property
    def shows_an_end(self) -> bool:
        """Whether ``head`` or ``tail`` shows a part of limited size, unlike ``tail -n +3``."""
        return self.count is None or not self.count[1].startswith("+")

    @property
    def may_replace(self) -> bool:
        """Whether the command allows replacing a file. ``-n`` wins over ``-f``."""
        return "f" in self.options and "n" not in self.options


def find_mistake(command: str) -> str | None:
    """Return why *command* can't run as it is written, or None if it can.

    A sign such as ``;`` is fine inside quotes, because no shell reads it. On Windows that holds
    only for what Hachi carries out itself: ``cmd.exe`` reads the signs when it starts a
    ``.cmd`` file.
    """
    if not command.strip() or "\0" in command:
        return "Give a program and its arguments, without null characters."
    words = command_words(command)
    if not words:
        return "A quote isn't closed. Put a name with an apostrophe in double quotes."
    bare = _QUOTED.sub("", command.strip())
    if "\n" in bare:
        return "Give one command per call, on one line."
    is_text = os.name != "nt" or is_native(program_name(words[0]))
    text = bare if is_text else command
    if _LONE_AMPERSAND.search(bare) or any(sign in text for sign in _SHELL_OPERATORS):
        return (
            "Shell operators are not allowed in run_terminal_command. "
            f"{_name_way_out(bare)} {suggest_file_tool(command)}"
        ).rstrip()
    return None


def _name_way_out(bare: str) -> str:
    """Return how to write a command without its shell operators, for its text without quotes."""
    if _ENTERS_A_FOLDER.fullmatch(bare):
        return "Give the folder as cwd, and only the rest as the command."
    if _HIDES_ERRORS.fullmatch(bare):
        return "Leave out 2>&1 or 2>/dev/null. The answer shows errors apart from the output."
    return "Provide a single executable with arguments only."


def explain_missing_program(name: str, folder: Path) -> str:
    """Return what to tell a model whose command starts a program that isn't there (BB-847).

    Args:
        name: The program, as the command names it.
        folder: Where the command runs.
    """
    if (folder / name).is_file():  # A script, so the system means what runs it.
        return f"The program in the first line of '{name}' isn't on this computer."
    other = _OTHER_NAMES.get(name, "")
    way_out = f" Use {other}." if other and shutil.which(other) else ""
    return f"There is no program '{name}' on this computer.{way_out}"


def program_name(word: str) -> str:
    """Return the name of the program that the first word of a command starts."""
    return Path(word).name.lower().removesuffix(".exe")


def is_native(program: str) -> bool:
    """Return whether Hachi carries out *program* itself and reads its options."""
    return program in _OPTIONS


def read_native_call(program: str, words: Sequence[str]) -> NativeCall:
    """Sort the words after *program* into options and operands.

    Raises:
        NativeCommandError: If the command has an option that Hachi can't follow, or a word
            that means something only to a shell.
    """
    operands: list[str] = []
    options: set[str] = set()
    count: tuple[str, str] | None = None
    rest = list(words)
    while rest:
        word = rest.pop(0)
        if word == "--":
            operands.extend(rest)
            break
        counted = _read_count(program, word, rest[0] if rest else "")
        letters = None if counted else _read_option(program, word)
        if counted:
            count = counted
            if word in _NUMBER_FOLLOWS:
                rest.pop(0)
        elif letters is None:
            operands.append(word)
        options.update(letters or ())
    for word in operands:
        _check_operand(word)
    return NativeCall(tuple(operands), frozenset(options), count)


def _read_count(program: str, word: str, following: str) -> tuple[str, str] | None:
    """Return an option of ``head`` or ``tail`` with its number, which can be the next word."""
    if program not in _COUNTED or not word.startswith("-") or word == "-":
        return None
    name, _, number = word.partition("=") if word.startswith("--") else (word[:2], "", word[2:])
    if re.fullmatch(r"-\d+", word):
        return "n", word[1:]
    letter = _LONG_OPTIONS.get(name, "?") if name.startswith("--") else name[1:]
    if letter not in _COUNTED[program]:
        return None
    if word in _NUMBER_FOLLOWS:
        number = following
    if not _COUNT.fullmatch(number):
        raise NativeCommandError(f"The option {name} of {program} needs a number.")
    return letter, number


def _check_operand(word: str) -> None:
    if not word:
        raise NativeCommandError("A name in the command is empty.")
    if _VARIABLE.search(word):
        raise NativeCommandError(
            f"No shell runs here, so the variable in '{word}' has no value. Write out the path."
        )
    if _BRACES.search(word):
        raise NativeCommandError(
            f"No shell runs here, so the braces in '{word}' stay as they are. Write each name."
        )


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


def names_no_entry(word: str) -> bool:
    """Return whether *word* ends with ``.`` or ``..``, and so names a folder only by its place."""
    return _NAMES_NO_ENTRY.search(word) is not None


def find_entry(word: str, folder: Path) -> Path:
    """Return the path of the file, folder, or link that *word* names.

    Raises:
        NativeCommandError: If there is none.
    """
    path = locate_entry(word, folder)
    if not os.path.lexists(path):
        hint = ""
        if re.search(r"[*?\[]", word):
            hint = " Hachi doesn't expand wildcards. List the folder, and then write each name."
        raise NativeCommandError(f"'{path}' does not exist.{hint}")
    if (word.endswith(_SEPARATORS) or names_no_entry(word)) and not path.is_dir():
        raise NativeCommandError(f"'{path}' isn't a folder.")
    return path


def new_entry(word: str, folder: Path) -> Path:
    """Return the path for something new.

    Raises:
        NativeCommandError: If the name holds a wildcard, which is always a mistake.
    """
    if "*" in word:
        raise NativeCommandError(f"Hachi doesn't expand the wildcard in '{word}'. Write the name.")
    return locate_entry(word, folder)
