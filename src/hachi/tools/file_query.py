"""Calculate over a file for the model, and save rows that it would otherwise write again."""

from __future__ import annotations

import codecs
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from hachi.core.config import ONLY_THE_USER_INSTALLS
from hachi.core.storage import (
    MissingReaderError,
    UnreadableFileError,
    is_document,
    resolve_media_type,
)
from hachi.tools._file_labels import label_file_text
from hachi.tools._file_reading import find_refusal, read_text
from hachi.tools._file_table import QueryError, ask, open_question
from hachi.tools._table_export import export
from hachi.tools.os_tools import (
    UnusableNameError,
    _normalize_user_path,
    find_write_refusal,
    take_snapshot,
)

if TYPE_CHECKING:
    from pathlib import Path

    from hachi.core.agent import ToolRegistry
    from hachi.core.security import InteractivePermissionGate, PermissionGate
    from hachi.core.storage import CheckpointManager

# prose: off
QUERY_FILE_SCHEMA: dict[str, Any] = {
    "name": "query_file",
    "description": (
        "Count, sum, average, group, sort, or filter what is in a file, or find its duplicates, "
        "with one SQL SELECT (SQLite). Always use it for that instead of doing it in your head. "
        "To put what it finds into a file, use save_query_result. A CSV, TSV, "
        "or Excel file is the table data, with the column names of its first row. Every text "
        "file, such as a log, is the table lines (number, text). split_part(text, separator, n) "
        "returns the nth part of a text. The file isn't changed."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The absolute or relative path to the file.",
            },
            "sql": {
                "type": "string",
                "description": (
                    "For example: SELECT city, SUM(price) AS total FROM data GROUP BY city "
                    "ORDER BY total DESC LIMIT 10"
                ),
            },
        },
        "required": ["path", "sql"],
    },
}

SAVE_QUERY_RESULT_SCHEMA: dict[str, Any] = {
    "name": "save_query_result",
    "description": (
        "Make a sorted, filtered, cleaned, or converted copy of a file, or remove its double "
        "lines or rows. It saves everything that a SELECT as for query_file finds, with every "
        "value as it is in the file. Always use it instead of writing rows yourself with "
        "write_file. Save rows as .csv or .tsv, and whole lines (SELECT text FROM lines) as any "
        "text file. save_as can be the same file, and rollback_changes brings the old one back."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The absolute or relative path of the file to read.",
            },
            "sql": {
                "type": "string",
                "description": (
                    "For example, without double lines and in the old order: "
                    "SELECT text FROM lines GROUP BY text ORDER BY MIN(number)"
                ),
            },
            "save_as": {
                "type": "string",
                "description": "The absolute or relative path of the file to write.",
            },
        },
        "required": ["path", "sql", "save_as"],
    },
}
# prose: on

_CSV = "text/csv"
_HEAD_BYTES = 65_536
_TABLE_KINDS = {".csv": "csv", ".tsv": "csv", ".xlsx": "sheets"}


def query_file(gate: PermissionGate | InteractivePermissionGate, path: str, sql: str) -> str:
    """Return what *sql* finds in a file, as text for the model.

    Args:
        gate: The session's permission gate.
        path: The file.
        sql: One ``SELECT`` statement for SQLite.
    """
    source = _find_source(gate, path)
    if isinstance(source, str):
        return source
    try:
        answer = ask(read_text(source), sql, _find_kind(source), _names_of(source, path))
    except (OSError, UnreadableFileError, QueryError) as exc:
        return _explain(exc, source)
    return label_file_text(answer, source.name)


@dataclass(frozen=True, slots=True)
class _Desk:
    """What the tools that write a file need."""

    gate: PermissionGate | InteractivePermissionGate
    checkpoints: CheckpointManager | None


def _save_query_result(desk: _Desk, path: str, sql: str, save_as: str) -> str:
    """Save what *sql* finds in the file at *path*. The answer never quotes a row."""
    source = _find_source(desk.gate, path)
    if isinstance(source, str):
        return source
    try:
        target = _normalize_user_path(save_as)
        if (refusal := find_write_refusal(desk.gate, target)) is not None:
            return refusal
        with open_question(
            read_text(source), sql, _find_kind(source), _names_of(source, path)
        ) as finding:
            result = export(finding, target.suffix.lower(), desk.gate.max_file_size_bytes)
        data = _like(source, result.text)
        if (failure := take_snapshot(desk.checkpoints, target, "save_query_result")) is not None:
            return failure
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    except UnusableNameError as exc:
        return f"Error: {exc}"
    except (OSError, UnreadableFileError, QueryError) as exc:
        return _explain(exc, source)
    return f"Saved {result.describe()} in '{target}'."


def _find_source(gate: PermissionGate | InteractivePermissionGate, path: str) -> Path | str:
    """Return the file at *path*, or as text why it can't be read."""
    try:
        source = _normalize_user_path(path)
    except UnusableNameError as exc:
        return f"Error: {exc}"
    if (refusal := find_refusal(gate, source)) is not None:
        return refusal
    return source if source.is_file() else f"Error: '{source}' does not exist or is not a file."


def _names_of(source: Path, path: str) -> tuple[str, ...]:
    """Return what a model may call the table of a file."""
    return (path, str(source), source.name, source.stem)


def _explain(exc: Exception, source: Path) -> str:
    if isinstance(exc, QueryError):
        return f"Error: {exc}\n{label_file_text(exc.tables, source.name)}"
    advice = f" {ONLY_THE_USER_INSTALLS}" if isinstance(exc, MissingReaderError) else ""
    return f"Error: {exc}{advice}"


def _like(source: Path, text: str) -> bytes:
    """Return *text* as data with the line ends of *source*, and its mark for Excel."""
    with source.open("rb") as file:
        head = file.read(_HEAD_BYTES)
    mark = codecs.BOM_UTF8 if head.startswith(codecs.BOM_UTF8) else b""
    is_text = not is_document(resolve_media_type(source.name))
    end = "\r\n" if is_text and b"\r\n" in head else "\n"
    return mark + text.replace("\n", end).encode("utf-8")


def _find_kind(path: Path) -> str:
    if resolve_media_type(path.name) == _CSV:
        return "csv"
    return _TABLE_KINDS.get(path.suffix.lower(), "")


def register_file_query(
    registry: ToolRegistry,
    gate: PermissionGate | InteractivePermissionGate,
    checkpoints: CheckpointManager | None = None,
) -> None:
    """Add ``query_file`` and ``save_query_result`` to *registry*, limited by *gate*.

    Args:
        registry: The session's tools.
        gate: The session's permission gate.
        checkpoints: Keeps a file as it was before it is replaced.
    """

    def _query_file(path: str, sql: str) -> str:
        return query_file(gate, path, sql)

    def save_query_result(path: str, sql: str, save_as: str) -> str:
        return _save_query_result(_Desk(gate, checkpoints), path, sql, save_as)

    registry.register(QUERY_FILE_SCHEMA, _query_file)
    registry.register(SAVE_QUERY_RESULT_SCHEMA, save_query_result)
