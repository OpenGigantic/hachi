"""Change a passage of a text file, and leave every other byte of it as it is."""

from __future__ import annotations

import codecs
import re
from collections import deque
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from hachi.core.errors import HachiError
from hachi.core.storage._atomic_io import DamagedFileError, atomic_write_document
from hachi.tools._file_reading import is_utf_8
from hachi.tools._paths import _normalize_user_path
from hachi.tools._text_formats import find_format_problem

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

# Each line end matches in one way only. A Windows line end never counts as two.
_LINE_END = re.compile("(?:\r\n|\r(?!\n)|(?<!\r)\n)")
_REMEMBERED_EDITS = 50

# prose: off
EDIT_FILE_SCHEMA: dict[str, Any] = {
    "name": "edit_file",
    "description": (
        "Change a part of a text file: replace old_text with new_text and keep the rest exactly "
        "as it is. Prefer this to write_file for an existing file. Read the file first."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The absolute or relative path to the file.",
            },
            "old_text": {
                "type": "string",
                "description": (
                    "The passage to replace, copied exactly with its spaces and line breaks. It "
                    "must be there once, so include a line around it if needed."
                ),
            },
            "new_text": {
                "type": "string",
                "description": (
                    "What to put in its place, with each line of old_text that should stay. Empty "
                    "to delete the passage."
                ),
            },
            "replace_all": {
                "type": "boolean",
                "description": "Replace every place that has old_text. Default false.",
            },
        },
        "required": ["path", "old_text", "new_text"],
    },
}
# prose: on


class EditError(HachiError):
    """An edit doesn't fit the file. The message tells the model what to do instead."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="tools.edit", http_status=422)


class RepeatedPassageError(EditError):
    """The passage is in the file more than once, so it doesn't tell which place is meant."""


def read_editable(path: Path) -> str:
    """Return the text of the file at *path* with its own line ends.

    Raises:
        EditError: If it isn't UTF-8 text.
        OSError: If it can't be read.
    """
    data = path.read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        if problem := find_format_problem(path):
            raise EditError(problem) from exc
        is_text = b"\0" not in data or data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
        advice = " write_file can write the whole text again." if is_text else ""
        raise EditError(
            f"'{path}' isn't UTF-8 text, so a part of it can't be replaced.{advice}"
        ) from exc


def replace_passage(text: str, old: str, new: str, *, everywhere: bool) -> tuple[str, int]:
    """Replace a passage, and return the new text with the number of places changed.

    ``read_file`` shows every line end as a line feed, so the line ends of the passage don't
    have to match. What takes its place gets the ones of that place.

    Args:
        text: The text of a file.
        old: The passage.
        new: What takes its place.
        everywhere: Whether to replace it in every place, and not only if there is one.

    Raises:
        EditError: If the passage is empty, or isn't there.
        RepeatedPassageError: If it is there more than once.
    """
    old_lines, new_lines = _LINE_END.split(old), _LINE_END.split(new)
    if not old:
        raise EditError("old_text is empty. Give the passage to replace.")
    if old_lines == new_lines:
        raise EditError("old_text and new_text are the same, so there is nothing to change.")
    passage = _LINE_END.pattern.join(re.escape(line) for line in old_lines)
    # A look ahead also finds a place that begins inside another one.
    places = sum(1 for _ in re.finditer(f"(?={passage})", text))
    if places == 0:
        advice = _explain_misfit(text, old) or (
            "Read the file again, and copy the passage exactly, with its spaces and line breaks."
        )
        raise EditError(f"old_text isn't in the file as it is. {advice}")
    if places > 1 and not everywhere:
        raise RepeatedPassageError(
            f"old_text is in the file {places} times. Add a line around the right place to "
            "old_text, and repeat it in new_text, because new_text replaces all of old_text. Or "
            "set replace_all to change every one."
        )
    usual_end = "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"

    def _fill_in(place: re.Match[str]) -> str:
        own_end = _LINE_END.search(place.group())
        return (own_end.group() if own_end else usual_end).join(new_lines)

    return re.subn(passage, _fill_in, text)


def _explain_misfit(text: str, old: str) -> str:
    """Return how *old* differs from its place in *text*, if only in what nobody sees (BB-846).

    That is the number of empty lines, and spaces at the end of a line. The answer has no word
    from the file, and it is empty if there isn't exactly one such place.
    """
    lines = _LINE_END.split(text)
    there, given = _read_filled_lines(lines), _read_filled_lines(_LINE_END.split(old))
    plain, words = ([line.rstrip() for _, line in part] for part in (there, given))
    starts = [at for at in range(len(plain)) if words and plain[at : at + len(words)] == words]
    if len(starts) != 1:
        return ""
    there = there[starts[0] : starts[0] + len(words)]
    found = [
        f"Its line {number} ends with {len(real) - len(real.rstrip())} spaces in the file."
        for (number, line), (_, real) in zip(given, there, strict=True)
        if line != real
    ]
    steps = zip(pairwise(given), pairwise(there), strict=True)
    for ((number, _), (following, _)), ((place, _), (after, _)) in steps:
        empty = lines[place : after - 1]
        if any(empty):
            found.append(f"Below its line {number}, the file has empty lines with spaces.")
        elif len(empty) != following - number - 1:
            found.append(
                f"After its line {number}, the file has {len(empty)} empty lines, and not "
                f"{following - number - 1}."
            )
    return " ".join(found) or "Leave out the empty lines at its beginning or end."


def _read_filled_lines(lines: Sequence[str]) -> list[tuple[int, str]]:
    """Return the lines that aren't empty, each with its number from 1 on."""
    return [(number, line) for number, line in enumerate(lines, 1) if line.strip()]


class RepeatedPassages:
    """The edits that failed because their passage was in the file more than once.

    The next call has to give more of the text around the place. A model that adds it to
    old_text only would delete it, and tell the person that all is well (BB-819). The next edit
    of the same file that works ends this.
    """

    def __init__(self) -> None:
        self._edits: deque[tuple[Path, str, str]] = deque(maxlen=_REMEMBERED_EDITS)

    def replace(self, path: Path, old: str, new: str, *, everywhere: bool) -> tuple[str, int]:
        """Return the text of the file at *path* after ``replace_passage``.

        Raises:
            EditError: If the edit doesn't fit the file, or only makes the passage of a failed
                edit longer.
            OSError: If the file can't be read.
        """
        text = read_editable(path)
        passage, change = (_LINE_END.sub("\n", part) for part in (old, new))
        if not everywhere and any(
            path == other and change == same and passage != part and part in passage
            for other, part, same in list(self._edits)
        ):
            way_out = (
                ""
                if change
                else (" Only if all of old_text should go, send the same call with replace_all.")
            )
            raise EditError(
                "This would delete what you added to old_text to find the place, because "
                f"new_text is still the same. Repeat it in new_text.{way_out}"
            )
        try:
            result = replace_passage(text, old, new, everywhere=everywhere)
        except RepeatedPassageError:
            self._edits.append((path, passage, change))
            raise
        self._edits = deque(
            (edit for edit in list(self._edits) if edit[0] != path), maxlen=_REMEMBERED_EDITS
        )
        return result


def describe_edit(old: str, new: str, places: int) -> str:
    """Return what ``replace_passage`` did, without a word from the file.

    A model can forget to repeat the lines around a passage, and it doesn't see that they are
    gone (BB-819).

    Args:
        old: The passage.
        new: What took its place.
        places: The number of places changed.
    """
    noun = "passage" if places == 1 else "passages"
    gone = (len(_LINE_END.findall(old)) - len(_LINE_END.findall(new))) * places
    if gone <= 0:
        return f"Replaced {places} {noun}"
    lines = "line" if gone == 1 else "lines"
    return f"Replaced {places} {noun}, which made the file {gone} {lines} shorter,"


def _raw_write_file(path: str, content: str) -> str:
    """Write string content to a local file, creating parent directories if necessary."""
    try:
        target = _normalize_user_path(path)
        if target.exists() and not target.is_file():
            return f"Error: '{target}' is not a regular file."
        if problem := find_format_problem(target):
            return f"Error: {problem}"
        target.parent.mkdir(parents=True, exist_ok=True)
        is_converted = target.is_file() and not is_utf_8(target)

        # Written beside the file and swapped in, so a failed write (a full disk, a size
        # limit) leaves the old text whole instead of truncated (issue #1024).
        atomic_write_document(target, content.encode("utf-8"))
        note = " It had another encoding before, and is saved as UTF-8 now." if is_converted else ""
        count = content.count("\n") + (content[-1:] not in {"", "\n"})
        size = f"{len(content)} characters in {count} {'line' if count == 1 else 'lines'}"
        return f"Successfully wrote {size} to '{target}'.{note}"
    except DamagedFileError as e:
        return f"Error writing file: {e}"
    except Exception as e:
        return f"Error writing file: {str(e)} The file was left as it was."
