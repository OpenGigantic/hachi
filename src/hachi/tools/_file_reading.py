"""Read a local file for the model, whole or in parts, as text that is labeled as data."""

from __future__ import annotations

import codecs
import contextlib
from typing import TYPE_CHECKING, Any

from hachi.core.config import ONLY_THE_USER_INSTALLS
from hachi.core.llm import repair_text
from hachi.core.security import take_guarded_part
from hachi.core.storage import (
    MissingReaderError,
    UnreadableFileError,
    extract_text,
    is_document,
    is_picture,
    resolve_media_type,
)
from hachi.tools._file_labels import label_file_text

if TYPE_CHECKING:
    from pathlib import Path

    from hachi.core.security import InteractivePermissionGate, PermissionGate

# The execution loop cuts a tool result here, so a longer part would lose its end.
MAX_PART_CHARS = 8_000
_MIN_PART_CHARS = 1_000  # A model that asks for 5 means lines.
_HEAD_BYTES = 65_536

# prose: off
PART_PROPERTIES: dict[str, Any] = {
    "offset": {
        "type": ["integer", "string"],
        "description": "Character to start at. Default 0.",
    },
    "limit": {
        "type": ["integer", "string"],
        "description": f"Characters to return, {_MIN_PART_CHARS} to {MAX_PART_CHARS}.",
    },
}

READ_FILE_SCHEMA: dict[str, Any] = {
    "name": "read_file",
    "description": (
        "Read a local file as text, including PDF, Word, and Excel files. A result holds up to "
        f"{MAX_PART_CHARS} characters; read on in a longer file with offset."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The absolute or relative path to the file to read.",
            },
            **PART_PROPERTIES,
        },
        "required": ["path"],
    },
}
# prose: on


def take_part(labeled: str, offset: int | None = None, limit: int | None = None) -> str:
    """Return the part of a labeled text that a tool call asks for.

    Without an offset and a limit, that is the whole text, which the execution loop cuts
    with a note about its length. A part has at least 1,000 characters.
    """
    # A model may send a number as text.
    start, size = int(offset or 0), int(limit or MAX_PART_CHARS)
    if not labeled or (start <= 0 and limit is None):
        return labeled
    size = min(max(size, _MIN_PART_CHARS), MAX_PART_CHARS)
    return take_guarded_part(labeled, start, size)


def read_labeled_file(path: Path, offset: int | None = None, limit: int | None = None) -> str:
    """Return the labeled text of the file at *path*, or the error that reading it gave.

    Args:
        path: The file. The text of a PDF, Word, or Excel file is extracted.
        offset: The first character to return, counted from 0.
        limit: How many characters to return, 1,000 to 8,000.
    """
    if is_picture(resolve_media_type(path.name)):
        return (
            "This file is a picture. Look at it with view_image, which "
            'use_tools(group="vision") makes available.'
        )
    try:
        content = read_text(path)
    except MissingReaderError as exc:
        return f"Error reading file: {exc} {ONLY_THE_USER_INSTALLS}"
    except (OSError, UnreadableFileError) as exc:
        return f"Error reading file: {exc}"
    return take_part(label_file_text(content, path.name), offset, limit)


def find_refusal(gate: PermissionGate | InteractivePermissionGate, target: Path) -> str | None:
    """Return why the file at *target* may not be read, or None if it may.

    Args:
        gate: The session's permission gate.
        target: The file, with links followed.
    """
    result = gate.check_path(str(target), "read")
    if not result.allowed:
        return f"Permission Denied: {result.reason}"

    # Fail CLOSED on the size check. If we cannot determine the
    # file size (e.g. a broken stat), refuse the read rather than swallowing the
    # error and proceeding with an unbounded read.
    #
    # `exists()` and `is_file()` are themselves stat() calls, so they belong INSIDE
    # the try: with the guard clause outside it, a broken stat raised OSError out of
    # the tool instead of refusing, and the fail-closed path was unreachable. The
    # tool must never propagate an exception for an unverifiable file.
    try:
        if target.exists() and target.is_file():
            file_size = target.stat().st_size
            if file_size > gate.max_file_size_bytes:
                return (
                    "Permission Denied: File exceeds configured max_file_size_mb. "
                    "Update device-permissions.og to raise the limit."
                )
    except Exception as exc:
        return (
            f"Permission Denied: Cannot determine file size for '{target}': {exc}. "
            "Read refused to avoid loading an unverified file."
        )
    return None


def is_utf_8(path: Path) -> bool:
    """Return whether the start of the file at *path* is UTF-8 text, or can't be read."""
    try:
        with path.open("rb") as data:
            codecs.getincrementaldecoder("utf-8")().decode(data.read(_HEAD_BYTES))
    except UnicodeDecodeError:
        return False
    except PermissionError:  # Hachi can still replace such a file.
        return True
    return True


def read_text(path: Path, *, keeps_line_ends: bool = False) -> str:
    """Return the text of the file at *path*, extracted if it's a document.

    Args:
        path: The file.
        keeps_line_ends: Whether the line ends stay as they are, and don't become line feeds.

    Raises:
        OSError: If the file can't be opened.
        UnreadableFileError: If the file has no text that Hachi can read.
    """
    media_type = resolve_media_type(path.name)
    if not is_document(media_type):
        end = "" if keeps_line_ends else None
        with (
            contextlib.suppress(UnicodeDecodeError),
            path.open(encoding="utf-8", newline=end) as file,
        ):
            return file.read()
    with path.open("rb") as data:
        return repair_text(extract_text(data, media_type))
