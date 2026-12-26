"""Write new Word and Excel files for the model, with the checks of ``write_file``.

``python-docx`` and ``openpyxl`` do the writing. They are optional, in the extra ``files``,
and without them the tools name the command that installs it.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from hachi.core.config import ONLY_THE_USER_INSTALLS, install_command
from hachi.core.storage import FileBusyError, atomic_write_document, hold_files
from hachi.tools._document_content import UnusableContentError
from hachi.tools._undo import note_result, take_snapshot
from hachi.tools._word_documents import build_word_document
from hachi.tools._workbooks import build_workbook
from hachi.tools.os_tools import (
    _TOO_LARGE_TO_WRITE,
    UnusableNameError,
    _normalize_user_path,
    find_write_refusal,
)

if TYPE_CHECKING:
    from pathlib import Path

    from hachi.core.agent import ToolRegistry
    from hachi.core.security import InteractivePermissionGate, PermissionGate
    from hachi.core.storage import CheckpointManager

_GROUP = "documents"

# prose: off
_REPLACE_ARGUMENT = {
    "type": "boolean",
    "description": (
        "Default false. Set it to true only if the user wants all of an existing file replaced."
    ),
}

WRITE_WORD_DOCUMENT_SCHEMA: dict[str, Any] = {
    "name": "write_word_document",
    "description": (
        "Write a new Word document (.docx), such as a letter or report, from headings, "
        "paragraphs, lists, and tables. It can't change an existing document. Text appears as "
        "it is, so use no Markdown or HTML. rollback_changes undoes it."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The absolute or relative path of the new file, ending in .docx.",
            },
            "content": {
                "type": "array",
                "description": (
                    'The parts from top to bottom, such as [{"type": "heading", "text": "Trip"}, '
                    '{"type": "paragraph", "text": "We leave on Friday."}, {"type": "list", '
                    '"items": ["Passport", "Tickets"]}, {"type": "table", "rows": [["Day", '
                    '"Plan"], ["Sat", "Forum"]]}]'
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {
                            "type": "string",
                            "enum": ["heading", "paragraph", "list", "table"],
                        },
                        "text": {
                            "type": "string",
                            "description": (
                                "For a heading or paragraph. An empty line starts a new paragraph."
                            ),
                        },
                        "level": {
                            "type": "integer",
                            "description": "For a heading: 1 (default) to 9.",
                        },
                        "items": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "For a list.",
                        },
                        "numbered": {
                            "type": "boolean",
                            "description": "For a list: numbers instead of bullets.",
                        },
                        "rows": {
                            "type": "array",
                            "items": {"type": "array", "items": {"type": "string"}},
                            "description": "For a table: equally long rows, the header first.",
                        },
                    },
                    "required": ["type"],
                },
            },
            "replace": _REPLACE_ARGUMENT,
        },
        "required": ["path", "content"],
    },
}

WRITE_EXCEL_WORKBOOK_SCHEMA: dict[str, Any] = {
    "name": "write_excel_workbook",
    "description": (
        "Write a new Excel workbook or spreadsheet (.xlsx), such as a budget, with one or more "
        "sheets of rows. It can't change an existing workbook. rollback_changes undoes it."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The absolute or relative path of the new file, ending in .xlsx.",
            },
            "sheets": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "At most 31 characters, without [ ] : * ? / \\",
                        },
                        "rows": {
                            "type": "array",
                            "description": (
                                "Equally long rows, the header first. A number is a number only "
                                'without quotes: 1200.5. "2026-12-31" and "2026-12-31 17:30" are '
                                'dates. Every other text stays as it is, such as "007" or "=1+1". '
                                'Only {"formula": "=SUM(B2:B9)"} is a formula. "" is an empty '
                                "cell."
                            ),
                            "items": {
                                "type": "array",
                                "items": {
                                    "anyOf": [
                                        {"type": "string"},
                                        {"type": "number"},
                                        {"type": "boolean"},
                                        {
                                            "type": "object",
                                            "properties": {"formula": {"type": "string"}},
                                            "required": ["formula"],
                                        },
                                    ]
                                },
                            },
                        },
                    },
                    "required": ["name", "rows"],
                },
            },
            "replace": _REPLACE_ARGUMENT,
        },
        "required": ["path", "sheets"],
    },
}
# prose: on


@dataclass(frozen=True, slots=True)
class _Desk:
    """What the tools that write a file need."""

    gate: PermissionGate | InteractivePermissionGate
    checkpoints: CheckpointManager | None


@dataclass(frozen=True, slots=True)
class _Format:
    """One kind of file that these tools write.

    Attributes:
        name: What people call it.
        suffix: The ending of its name.
        tool: The tool that writes it.
        package: The optional library that the tool needs.
        instead: What works without the optional library.
    """

    name: str
    suffix: str
    tool: str
    package: str
    instead: str


_WORD = _Format(
    name="Word document",
    suffix=".docx",
    tool="write_word_document",
    package="docx",
    instead="A .html file from write_file, which Word opens",
)
_EXCEL = _Format(
    name="Excel workbook",
    suffix=".xlsx",
    tool="write_excel_workbook",
    package="openpyxl",
    instead="A .csv file from write_file, which Excel opens",
)


def _write_word(desk: _Desk, path: str, content: object, *, replace: bool) -> str:
    if (problem := _find_missing_part(_WORD)) is not None:
        return problem
    try:
        target = _find_target(path, _WORD)
        data, summary = build_word_document(content)
    except (UnusableNameError, UnusableContentError) as exc:
        return f"Error: {exc}"
    failure, note = _save(desk, _WORD, target, data, replace=replace)
    return failure or f"Saved a {_WORD.name} with {summary} in '{target}'.{note}"


def _write_excel(desk: _Desk, path: str, sheets: object, *, replace: bool) -> str:
    if (problem := _find_missing_part(_EXCEL)) is not None:
        return problem
    try:
        target = _find_target(path, _EXCEL)
        workbook = build_workbook(sheets)
    except (UnusableNameError, UnusableContentError) as exc:
        return f"Error: {exc}"
    failure, note = _save(desk, _EXCEL, target, workbook.data, replace=replace)
    if failure:
        return failure
    if workbook.long_numbers:
        note += (
            f" Numbers with more than 15 digits were saved as text ({workbook.long_numbers}), "
            "because Excel would cut them."
        )
    if workbook.has_formulas:
        note += (
            " Excel calculates the formulas when it opens the file. Until somebody saves it "
            "there, read_file and query_file show those cells as empty."
        )
    return f"Saved an {_EXCEL.name} in '{target}': {workbook.summary}.{note}"


def _find_target(path: str, kind: _Format) -> Path:
    """Return the place that *path* leads to, through links, if its ending fits.

    Raises:
        UnusableContentError: If the file has another ending.
        UnusableNameError: If the operating system can't use the path.
    """
    target = _normalize_user_path(path)
    if target.suffix.lower() != kind.suffix:
        raise UnusableContentError(
            f"'{target.name}'",
            f"doesn't end with {kind.suffix}, and {kind.tool} writes only such files.",
        )
    return target


def _find_missing_part(kind: _Format) -> str | None:
    """Return how the user gets the library that writes such files, or None if it is there."""
    if importlib.util.find_spec(kind.package) is not None:
        return None
    return (
        f"Writing a new {kind.name} takes `{install_command('files')}` and a restart of Hachi. "
        f"{ONLY_THE_USER_INSTALLS} {kind.instead}, works without it."
    )


def _save(
    desk: _Desk, kind: _Format, target: Path, data: bytes, *, replace: bool
) -> tuple[str, str]:
    """Write *data* to *target* after the checks of ``write_file``.

    Returns:
        Why nothing was written, or an empty text, and what else the model has to know.
    """
    if (refusal := find_write_refusal(desk.gate, target, is_text=False)) is not None:
        return refusal, ""
    if len(data) > desk.gate.max_file_size_bytes:
        return _TOO_LARGE_TO_WRITE, ""
    is_there = target.exists()
    if is_there and (refusal := _find_reason_to_keep(desk, kind, target, replace=replace)):
        return refusal, ""
    if failure := _write(desk, kind, target, data, may_exist=is_there):
        return failure, ""
    return "", " rollback_changes brings the old file back." if is_there else ""


def _write(desk: _Desk, kind: _Format, target: Path, data: bytes, *, may_exist: bool) -> str:
    """Write *data* while no other call changes *target*, and return why it didn't work, if so."""
    try:
        with hold_files(target):
            if target.exists() and not may_exist:  # Another call was faster.
                return _explain_existing(kind, target)
            if (failure := take_snapshot(desk.checkpoints, target, kind.tool)) is not None:
                return failure
            atomic_write_document(target, data)
            note_result(desk.checkpoints, target)
    except FileBusyError as exc:
        return f"Error: {exc}"
    except OSError as exc:
        return f"Error writing file: {exc}. Nothing was changed."
    return ""


def _explain_existing(kind: _Format, target: Path) -> str:
    return (
        f"Error: '{target}' exists already. {kind.tool} makes new files and can't change one, "
        "so everything in it would be lost. Choose another name. If the user wants all of it "
        "replaced, call again with replace set to true."
    )


def _find_reason_to_keep(desk: _Desk, kind: _Format, target: Path, *, replace: bool) -> str:
    """Return why the file at *target* stays, or an empty text if a person lets it go."""
    if not replace:
        return _explain_existing(kind, target)
    verdict = desk.gate.require_action(
        "overwrite_file",  # The approval pages rate a request by such words in its name.
        f"Replace {target}",
        f"The new {kind.name} takes the place of everything in this file.",
    )
    if not verdict.allowed:
        return f"Permission Denied: {verdict.reason} You can choose another name for the new file."
    if target.resolve() != target:
        return f"Permission Denied: '{target}' changed while the request was waiting."
    return ""


def register_document_tools(
    registry: ToolRegistry,
    gate: PermissionGate | InteractivePermissionGate,
    checkpoints: CheckpointManager | None = None,
) -> None:
    """Add the tools that write Word and Excel files to *registry*, limited by *gate*.

    Args:
        registry: The session's tools.
        gate: The session's permission gate.
        checkpoints: Keeps a file as it was before it is replaced.
    """
    desk = _Desk(gate, checkpoints)

    def _write_word_document(path: str, content: list[Any], *, replace: bool = False) -> str:
        return _write_word(desk, path, content, replace=replace)

    def _write_excel_workbook(path: str, sheets: list[Any], *, replace: bool = False) -> str:
        return _write_excel(desk, path, sheets, replace=replace)

    registry.register(WRITE_WORD_DOCUMENT_SCHEMA, _write_word_document, group=_GROUP)
    registry.register(WRITE_EXCEL_WORKBOOK_SCHEMA, _write_excel_workbook, group=_GROUP)
