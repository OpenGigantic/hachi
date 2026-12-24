"""Change a passage of a text file, and leave every other byte of it as it is."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from pathlib import Path

_LINE_END = re.compile("\r?\n")

# prose: off
EDIT_FILE_SCHEMA: dict[str, Any] = {
    "name": "edit_file",
    "description": (
        "Change a part of an existing text file: replace old_text with new_text and keep the rest "
        "exactly as it is. Prefer this to write_file for every change to an existing file. "
        "Read the file first."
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
                    "The passage to replace, copied exactly from the file with its spaces and "
                    "line breaks. It must be there once, so include a line around it if needed."
                ),
            },
            "new_text": {
                "type": "string",
                "description": "What to put in its place. Empty to delete the passage.",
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


def read_editable(path: Path) -> str:
    """Return the text of the file at *path* with its own line ends.

    Raises:
        EditError: If it isn't UTF-8 text.
        OSError: If it can't be read.
    """
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EditError(
            f"'{path}' isn't UTF-8 text, so a part of it can't be replaced. "
            "write_file can write the whole text again."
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
        EditError: If the passage is empty, isn't there, or is there more than once.
    """
    old_lines, new_lines = _LINE_END.split(old), _LINE_END.split(new)
    if not old:
        raise EditError("old_text is empty. Give the passage to replace.")
    if old_lines == new_lines:
        raise EditError("old_text and new_text are the same, so there is nothing to change.")
    passage = re.compile(_LINE_END.pattern.join(re.escape(line) for line in old_lines))
    places = sum(1 for _ in passage.finditer(text))
    if places == 0:
        raise EditError(
            "old_text isn't in the file. Read the file again, and copy the passage exactly, "
            "with its spaces and line breaks."
        )
    if places > 1 and not everywhere:
        raise EditError(
            f"old_text is in the file {places} times. Include more of the text around the place "
            "you mean, or set replace_all to change every one."
        )
    usual_end = "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"

    def _fill_in(place: re.Match[str]) -> str:
        own_end = _LINE_END.search(place.group())
        return (own_end.group() if own_end else usual_end).join(new_lines)

    return passage.sub(_fill_in, text), places
