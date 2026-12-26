"""Calculate over a file for the model, and save rows that it would otherwise write again."""

from __future__ import annotations

import codecs
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hachi.core.config import ONLY_THE_USER_INSTALLS
from hachi.core.errors import HachiError
from hachi.core.storage import (
    FileBusyError,
    MissingReaderError,
    UnreadableFileError,
    hold_files,
    is_document,
    resolve_media_type,
)
from hachi.tools._file_labels import label_file_text
from hachi.tools._file_reading import find_refusal, is_utf_8, read_text
from hachi.tools._table_export import Layout, count_source, export
from hachi.tools._table_questions import QueryError, Source, ask, open_question
from hachi.tools._undo import note_result, take_snapshot
from hachi.tools.os_tools import (
    UnusableNameError,
    _normalize_user_path,
    find_write_refusal,
)

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry
    from hachi.core.security import InteractivePermissionGate, PermissionGate
    from hachi.core.storage import CheckpointManager

# prose: off
QUERY_FILE_SCHEMA: dict[str, Any] = {
    "name": "query_file",
    "description": (
        "Count, sum, average, group, sort, filter, or compare what is in files, or find "
        "duplicates, with one SQL SELECT (SQLite). Always use it for that instead of doing it in "
        "your head. To sort, filter, clean, convert, or merge files, or to remove double lines, "
        "also set save_as: that saves every row it finds, which is safer than writing them "
        "yourself. A CSV, TSV, or Excel file is the table data, with the column names of its "
        "first row. Every text file, such as a log, is the table lines (number, text). Other "
        "files of the folder are tables by name, so this compares two lists: SELECT text FROM "
        'lines EXCEPT SELECT text FROM "new.txt". split_part(text, separator, n) returns the '
        "nth part of a text."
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
            "save_as": {
                "type": "string",
                "description": (
                    "The file to save all rows in: .csv or .tsv, or any text file for whole "
                    "lines (SELECT text FROM lines). It can be the same file, and "
                    "rollback_changes brings the old one back. To remove double lines: "
                    "SELECT text FROM lines GROUP BY text ORDER BY MIN(number)"
                ),
            },
        },
        "required": ["path", "sql"],
    },
}
# prose: on

_CSV = "text/csv"
_NEW_ENCODING = " The old file has another encoding. This one is UTF-8."
_TABLE_KINDS = {".csv": "csv", ".tsv": "tsv", ".xlsx": "sheets"}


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
    files = _Files(gate, source)
    try:
        answer = ask(files.read(source, (path,)), sql, files.find)
    except (OSError, UnreadableFileError, QueryError, _UnusableFileError) as exc:
        return _explain(exc, source)
    return label_file_text(answer, source.name)


class _UnusableFileError(HachiError):
    """Hachi may not read a file that a question names, or can't. The message says why."""


@dataclass(slots=True)
class _Files:
    """Reads the files that one question names.

    Attributes:
        gate: The session's permission gate.
        first: The file that the question is about.
        keeps_line_ends: Whether the line ends of the files stay as they are.
    """

    gate: PermissionGate | InteractivePermissionGate
    first: Path
    keeps_line_ends: bool = False
    _bytes: int = 0

    def read(self, file: Path, names: tuple[str, ...]) -> Source:
        """Return a file that Hachi may read, with *names* and those of the file."""
        self._bytes += file.stat().st_size
        if self._bytes > self.gate.max_file_size_bytes:
            raise _UnusableFileError("Error: The files are too large together. Ask about fewer.")
        text = read_text(file, keeps_line_ends=self.keeps_line_ends)
        return Source(text, _find_kind(file), (*names, str(file), file.name, file.stem))

    def find(self, name: str) -> Source | None:
        """Return the file that a question calls *name*, or None if there is none.

        Raises:
            _UnusableFileError: Hachi may not read that file, or can't.
        """
        refusal = None
        for path in self._guess_paths(name):
            try:
                file = _normalize_user_path(path)
            except UnusableNameError:
                continue
            refusal_here = find_refusal(self.gate, file)
            refusal = refusal or refusal_here
            if refusal_here is None and file.is_file():
                try:
                    return self.read(file, (name,))
                except (OSError, UnreadableFileError) as exc:
                    raise _UnusableFileError(f"{_explain(exc, file)} That was '{file}'.") from exc
        if refusal is not None:
            raise _UnusableFileError(refusal)
        return None

    def _guess_paths(self, name: str) -> list[str]:
        """Return where the file can be: beside the first one, or where a path leads."""
        folder = self.first.parent
        beside = str(folder / name)
        if "/" in name or "\\" in name:
            return [beside, name]
        if Path(beside).exists() or find_refusal(self.gate, folder) is not None:
            return [beside]
        files = list(folder.iterdir())
        same = [str(file) for file in files if file.name.lower() == name.lower()]
        same = same or [str(file) for file in files if file.stem.lower() == name.lower()]
        return same if len(same) == 1 else []


@dataclass(frozen=True, slots=True)
class _Desk:
    """What the tools that write a file need."""

    gate: PermissionGate | InteractivePermissionGate
    checkpoints: CheckpointManager | None


def _save_answer(desk: _Desk, path: str, sql: str, save_as: str) -> str:
    """Save what *sql* finds in the file at *path*. The answer never quotes a row."""
    source = _find_source(desk.gate, path)
    if isinstance(source, str):
        return source
    try:
        target = _normalize_user_path(save_as)
        before = _read_current(target)
        files = _Files(desk.gate, source, keeps_line_ends=True)
        first = files.read(source, (path,))
        layout = Layout(
            suffix=target.suffix.lower(),
            old_suffix=source.suffix.lower(),
            line_end=_find_line_end(source, first.text),
            most_bytes=desk.gate.max_file_size_bytes,
        )
        with open_question(first, sql, files.find) as finding:
            result = export(finding, layout)
            remarks = count_source(finding) + finding.warn() + finding.describe_texts()
        if (refusal := find_write_refusal(desk.gate, target)) is not None:
            return refusal
        data = _find_mark(source) + result.text.encode("utf-8")
        note = "" if _is_document(source) or is_utf_8(source) else _NEW_ENCODING
        if (failure := _replace(desk, target, data, before)) is not None:
            return failure
    except UnusableNameError as exc:
        return f"Error: {exc}"
    except (OSError, UnreadableFileError, QueryError, _UnusableFileError, FileBusyError) as exc:
        return _explain(exc, source)
    return f"{result.describe(target)}{remarks}{note}"


def _replace(desk: _Desk, target: Path, data: bytes, before: bytes | None) -> str | None:
    """Write *data* to *target*, or return why that failed and what to do.

    *before* is what the file had when the question started. The question can take long and
    can ask the person, so the file isn't held then. A change made meanwhile is kept.
    """
    with hold_files(target):
        if _read_current(target) != before:
            return (
                f"Error: '{target}' changed while the question was worked out, so it wasn't "
                "replaced. Send the call again."
            )
        if (failure := take_snapshot(desk.checkpoints, target, "query_file")) is not None:
            return failure
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            target.write_bytes(data)
        except OSError as exc:
            return (
                f"Error: {exc}. '{target}' may be incomplete now. rollback_changes brings back "
                "what was there."
            )
        note_result(desk.checkpoints, target)
    return None


def _read_current(path: Path) -> bytes | None:
    """Return what the file at *path* has now, or None if there is no file that can be read."""
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _find_source(gate: PermissionGate | InteractivePermissionGate, path: str) -> Path | str:
    """Return the file at *path*, or as text why it can't be read."""
    try:
        source = _normalize_user_path(path)
    except UnusableNameError as exc:
        return f"Error: {exc}"
    if (refusal := find_refusal(gate, source)) is not None:
        return refusal
    if source.is_dir():
        return (
            f"Error: '{source}' is a folder. Give one of its files as path, and name others in sql."
        )
    return source if source.is_file() else f"Error: '{source}' does not exist or is not a file."


def _explain(exc: Exception, source: Path) -> str:
    if isinstance(exc, _UnusableFileError):
        return str(exc)
    if isinstance(exc, QueryError):
        return f"Error: {exc}\n{label_file_text(exc.tables, source.name)}"
    advice = f" {ONLY_THE_USER_INSTALLS}" if isinstance(exc, MissingReaderError) else ""
    return f"Error: {exc}{advice}"


def _is_document(source: Path) -> bool:
    return is_document(resolve_media_type(source.name))


def _find_line_end(source: Path, text: str) -> str:
    """Return the usual line end of *text*, or a line feed if it comes from a document."""
    if _find_kind(source):  # Cells can have line breaks of their own.
        is_windows = 0 < text.find("\r\n") < text.find("\n")
    else:
        is_windows = text.count("\r\n") * 2 > text.count("\n")
    return "\r\n" if is_windows and not _is_document(source) else "\n"


def _find_mark(source: Path) -> bytes:
    """Return the mark at the start of a file that tells Excel its encoding, if it has one."""
    with source.open("rb") as file:
        has_mark = file.read(len(codecs.BOM_UTF8)) == codecs.BOM_UTF8
    return codecs.BOM_UTF8 if has_mark else b""


def _find_kind(path: Path) -> str:
    if resolve_media_type(path.name) == _CSV:
        return "csv"
    return _TABLE_KINDS.get(path.suffix.lower(), "")


def register_file_query(
    registry: ToolRegistry,
    gate: PermissionGate | InteractivePermissionGate,
    checkpoints: CheckpointManager | None = None,
) -> None:
    """Add ``query_file`` to *registry*, limited by *gate*.

    Args:
        registry: The session's tools.
        gate: The session's permission gate.
        checkpoints: Keeps a file as it was before it is replaced.
    """

    def _query_file(path: str, sql: str, save_as: str = "") -> str:
        if save_as:
            return _save_answer(_Desk(gate, checkpoints), path, sql, save_as)
        return query_file(gate, path, sql)

    registry.register(QUERY_FILE_SCHEMA, _query_file)
