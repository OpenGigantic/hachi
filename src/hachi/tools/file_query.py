"""Calculate over a file for the model, which can't add up hundreds of rows in its head."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hachi.core.config import ONLY_THE_USER_INSTALLS
from hachi.core.storage import MissingReaderError, UnreadableFileError, resolve_media_type
from hachi.tools._file_labels import label_file_text
from hachi.tools._file_reading import find_refusal, read_text
from hachi.tools._file_table import QueryError, ask
from hachi.tools.os_tools import UnusableNameError, _normalize_user_path

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from hachi.core.agent import ToolRegistry
    from hachi.core.security import InteractivePermissionGate, PermissionGate

# prose: off
QUERY_FILE_SCHEMA: dict[str, Any] = {
    "name": "query_file",
    "description": (
        "Count, sum, average, group, sort, or filter what is in a file, or find its duplicates, "
        "with one SQL SELECT (SQLite). Always use it for that instead of doing it in your head, "
        "also before you write a sorted, filtered, or cleaned file. A CSV, TSV, "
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
# prose: on

_CSV = "text/csv"
_TABLE_KINDS = {".csv": "csv", ".tsv": "csv", ".xlsx": "sheets"}


def query_file(gate: PermissionGate | InteractivePermissionGate, path: str, sql: str) -> str:
    """Return what *sql* finds in a file, as text for the model.

    Args:
        gate: The session's permission gate.
        path: The file.
        sql: One ``SELECT`` statement for SQLite.
    """
    try:
        target = _normalize_user_path(path)
    except UnusableNameError as exc:
        return f"Error: {exc}"
    if (refusal := find_refusal(gate, target)) is not None:
        return refusal
    if not target.is_file():
        return f"Error: '{target}' does not exist or is not a file."
    return _answer(target, sql, (path, str(target), target.name, target.stem))


def _answer(target: Path, sql: str, names: Iterable[str]) -> str:
    """Return the answer about a file that may be read. A model may call its table by *names*."""
    try:
        answer = ask(read_text(target), sql, _find_kind(target), names)
        return label_file_text(answer, target.name)
    except MissingReaderError as exc:
        return f"Error reading file: {exc} {ONLY_THE_USER_INSTALLS}"
    except (OSError, UnreadableFileError) as exc:
        return f"Error reading file: {exc}"
    except QueryError as exc:
        return f"Error: {exc}\n{label_file_text(exc.tables, target.name)}"


def _find_kind(path: Path) -> str:
    if resolve_media_type(path.name) == _CSV:
        return "csv"
    return _TABLE_KINDS.get(path.suffix.lower(), "")


def register_file_query(
    registry: ToolRegistry, gate: PermissionGate | InteractivePermissionGate
) -> None:
    """Add ``query_file`` to *registry*, limited by *gate*."""

    def _query_file(path: str, sql: str) -> str:
        return query_file(gate, path, sql)

    registry.register(QUERY_FILE_SCHEMA, _query_file)
