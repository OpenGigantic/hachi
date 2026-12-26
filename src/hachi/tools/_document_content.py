"""Check what a model wants to write into a Word or Excel file, before a file is touched."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError

from hachi.core.errors import ToolError

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from pydantic import TypeAdapter

_Content = TypeVar("_Content")
# XML has no way to write these, and both formats are XML inside.
_UNWRITABLE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
# What the entries of an argument are called, and the entries of an entry.
_ENTRIES = {
    "content": ("part",),
    "items": ("item",),
    "rows": ("row", "column"),
    "sheets": ("sheet",),
}


class DocumentPart(BaseModel):
    """A part of a document as a model sends it. An unknown or converted value is a mistake."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class UnusableContentError(ToolError):
    """The content doesn't fit into the file. The message says where, why, and what to do."""

    def __init__(self, place: str, reason: str) -> None:
        """Create the error.

        Args:
            place: Which part of the content is wrong.
            reason: What is wrong with it, as the rest of a sentence that begins with *place*.
        """
        super().__init__(f"{place} {reason}", code="tools.document", http_status=422)


def read_content(
    kind: TypeAdapter[_Content], sent: object, name: str, tags: Collection[str] = ()
) -> _Content:
    """Return what a model *sent* as typed content.

    Args:
        kind: What the content has to be.
        sent: The argument of the tool call.
        name: The name of that argument.
        tags: The kinds of parts that *kind* tells apart. Pydantic names them like fields.

    Raises:
        UnusableContentError: If it is something else. The message names the first mistake.
    """
    try:
        return kind.validate_python(sent)
    except ValidationError as exc:
        mistake = exc.errors(include_url=False)[0]
        reason = mistake["msg"].removeprefix("Value error, ")
        place = name_place(name, *(step for step in mistake["loc"] if step not in tags))
        raise UnusableContentError(place, f"can't be used: {reason}.") from exc


def name_place(name: str, *steps: int | str) -> str:
    """Return where something is in the argument *name*, such as ``sheets, sheet 1, row 2``.

    Args:
        name: The name of the argument.
        steps: The way to it, as fields and positions. The words count from 1.
    """
    words, entries = [name], list(_ENTRIES[name])
    for step in steps:
        if isinstance(step, int):
            words.append(f"{entries.pop(0)} {step + 1}")
        else:
            words.append(step)
            entries = list(_ENTRIES.get(step, ()))
    return ", ".join(words)


def write_text(text: str, place: str) -> str:
    """Return *text* with line feeds as line ends.

    Args:
        text: A text for a document.
        place: Where it goes, for the message.

    Raises:
        UnusableContentError: If it has a character that neither format can hold.
    """
    found = _UNWRITABLE.search(text)
    if found is not None:
        raise UnusableContentError(
            place,
            f"has the character U+{ord(found.group()):04X}, which Word and Excel files can't "
            "hold. Leave it out.",
        )
    return text.replace("\r\n", "\n").replace("\r", "\n")


def check_rows(rows: Sequence[Sequence[Any]], place: str, most_columns: int) -> None:
    """Refuse a table whose rows aren't equally long.

    Args:
        rows: The rows, with the header first.
        place: Which table it is, for the message.
        most_columns: How many columns the format allows.

    Raises:
        UnusableContentError: If a row is shorter or longer than the first one, or if the table
            has no columns or too many.
    """
    width = len(rows[0])
    if not width:
        raise UnusableContentError(place, "has no cells in its first row.")
    if width > most_columns:
        raise UnusableContentError(place, f"has {width:,} columns. At most {most_columns:,} fit.")
    for number, row in enumerate(rows, 1):
        if len(row) != width:
            cells = f"{len(row)} {'cell' if len(row) == 1 else 'cells'}"
            raise UnusableContentError(
                f"{place}, row {number}",
                f"has {cells}, and the first row has {width}. Give every row the same number of "
                'cells, with "" for an empty one.',
            )
