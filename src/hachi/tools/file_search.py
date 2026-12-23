"""Find files by name or by what is in them, in the folders that the user opened to Hachi."""

from __future__ import annotations

import fnmatch
import os
import stat
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any

from hachi.core.security import InteractivePermissionGate, guard_untrusted
from hachi.core.storage import (
    UnreadableFileError,
    extract_text,
    is_document,
    resolve_media_type,
)
from hachi.tools.os_tools import _normalize_user_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from hachi.core.agent import ToolRegistry
    from hachi.core.security import PermissionGate

_MOST_SECONDS = 20
_MOST_SHOWN = 30
_MOST_LINES = 3
_LINE_CHARS = 200
_SKIPPED_FOLDERS = frozenset({"node_modules", "__pycache__"})
# macOS sets this flag on an iCloud file that isn't on this computer. Reading would download it.
_NOT_DOWNLOADED = 0x40000000

# prose: off
FIND_FILES_SCHEMA: dict[str, Any] = {
    "name": "find_files",
    "description": (
        "Find the user's files by name, by words in them, or both. Reads text, PDF, Word, and "
        "Excel files. Returns paths with sizes, dates, and matching lines, newest first. Skips "
        "hidden files and links."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "words": {
                "type": "string",
                "description": "Words that a file's name or text must all contain, in any order.",
            },
            "name": {
                "type": "string",
                "description": "Part of the file's name, or a pattern such as *.pdf.",
            },
            "folder": {
                "type": "string",
                "description": "Folder to search. Default: every folder that Hachi may open.",
            },
        },
    },
}
# prose: on


@dataclass(frozen=True)
class _File:
    path: Path
    info: os.stat_result


@dataclass(frozen=True)
class _Match:
    file: _File
    lines: tuple[str, ...] = ()


@dataclass
class _Search:
    """One search: what it looks for, and what it had to leave out so far."""

    words: tuple[str, ...]
    pattern: str
    deadline: float
    left_out: Counter[str] = field(default_factory=Counter)
    is_late: bool = False

    def has_time(self) -> bool:
        self.is_late = self.is_late or monotonic() > self.deadline
        return not self.is_late

    def match(self, file: _File) -> _Match | None:
        """Return the match if the words are in the file's name and text, else None."""
        name = _fold(file.path.name)
        missing = [word for word in self.words if word not in name]
        if not missing:
            return _Match(file)
        text = self._read(file)
        folded = _fold(text)
        if not all(word in folded for word in missing):
            return None
        found = [line for line in text.splitlines() if any(w in _fold(line) for w in missing)]
        return _Match(file, tuple(_shorten(line, missing) for line in found[:_MOST_LINES]))

    def _read(self, file: _File) -> str:
        if getattr(file.info, "st_flags", 0) & _NOT_DOWNLOADED:
            self.left_out["They are only in iCloud."] += 1
            return ""
        media_type = resolve_media_type(file.path.name)
        try:
            with file.path.open("rb") as data:
                return extract_text(data, media_type) if file.info.st_size else ""
        except UnreadableFileError as exc:
            reason = str(exc) if is_document(media_type) else "They hold no text, like pictures."
            self.left_out[reason] += 1
        except OSError:
            self.left_out["They couldn't be opened."] += 1
        return ""


def _fold(text: str) -> str:
    """Return *text* in the form in which two spellings of a word are the same."""
    return unicodedata.normalize("NFC", text).casefold()


def _shorten(line: str, words: list[str]) -> str:
    start = min((at for word in words if (at := _fold(line).find(word)) >= 0), default=0)
    return line[max(0, start - _LINE_CHARS // 4) :][:_LINE_CHARS].strip()


def _list_files(folder: Path, may_open: Callable[[Path], bool], search: _Search) -> Iterator[_File]:
    """Yield the files in *folder* whose names fit, without following a link."""
    for place, folders, names in os.walk(folder):
        if not search.has_time():
            return
        folders[:] = [
            name
            for name in sorted(folders)
            if not name.startswith(".")
            and name not in _SKIPPED_FOLDERS
            and may_open(Path(place, name))
        ]
        for name in names:
            if name.startswith(".") or not fnmatch.fnmatchcase(_fold(name), search.pattern):
                continue
            path = Path(place, name)
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and may_open(path):
                yield _File(path, info)


def _is_slow_to_read(file: _File) -> bool:
    return is_document(resolve_media_type(file.path.name))


def _describe(match: _Match) -> str:
    info = match.file.info
    changed = datetime.fromtimestamp(info.st_mtime).astimezone().strftime("%Y-%m-%d %H:%M")
    lines = [f"{match.file.path} ({info.st_size:,} bytes, changed {changed})"]
    return "\n".join([*lines, *(f"  | {line}" for line in match.lines)])


def _report(matches: list[_Match], folders: list[Path], search: _Search) -> str:
    where = ", ".join(str(folder) for folder in folders)
    count = f"Found {len(matches)} file{'s' * (len(matches) != 1)}" if matches else "No files found"
    more = f" These are the {_MOST_SHOWN} newest." if len(matches) > _MOST_SHOWN else ""
    newest = sorted(matches, key=lambda match: match.file.info.st_mtime, reverse=True)
    parts = [f"{count} in {where}.{more}", *(_describe(match) for match in newest[:_MOST_SHOWN])]
    for reason, number in search.left_out.most_common():
        parts.append(f"Not searched: {number} file{'s' * (number != 1)}. {reason}")
    if search.is_late:
        parts.append("The search isn't complete, because the time was up. Name a smaller folder.")
    return "\n".join(parts)


def find_files(
    gate: PermissionGate | InteractivePermissionGate,
    words: str = "",
    name: str = "",
    folder: str = "",
) -> str:
    """Return the files that fit, as text for the model.

    Only a folder that the call names can lead to a question to the user. A place in it that
    no approval can open is left out.

    Args:
        gate: The session's permission gate.
        words: Words that the name or the text of a file must all contain.
        name: A part of the file's name, or a pattern with ``*`` or ``?``.
        folder: The folder to search, or empty for every allowed folder.
    """
    if not words.strip() and not name.strip():
        return "Error: Give words, a name, or both."
    if folder.strip():
        named = _normalize_user_path(folder)
        verdict = gate.check_path(str(named), "read")
        if not verdict.allowed:
            return f"Permission Denied: {verdict.reason}"
        if not named.is_dir():
            return f"Error: '{named}' isn't a folder."
        folders = [named]
    else:
        opened = [path for path in gate.get_allowed_paths() if path.is_dir()]
        folders = [path for path in opened if not any(other in path.parents for other in opened)]
    look = gate.preview_path if isinstance(gate, InteractivePermissionGate) else gate.check_path

    pattern = _fold(name.strip()).replace("[", "[[]")  # A name can hold brackets.
    search = _Search(
        words=tuple(_fold(words).split()),
        pattern=pattern if any(sign in pattern for sign in "*?") else f"*{pattern}*",
        deadline=monotonic() + _MOST_SECONDS,
    )
    files = [
        file
        for start in folders
        for file in _list_files(start, lambda path: not look(str(path), "read").final, search)
    ]
    matches = []
    for file in sorted(files, key=_is_slow_to_read):
        if not search.has_time():
            break
        match = search.match(file)
        if match is not None:
            matches.append(match)
    return guard_untrusted(_report(matches, folders, search), source="file search")[0]


def register_file_search(
    registry: ToolRegistry, gate: PermissionGate | InteractivePermissionGate
) -> None:
    """Add ``find_files`` to *registry*, limited by *gate*."""

    def _find_files(words: str = "", name: str = "", folder: str = "") -> str:
        return find_files(gate, words, name, folder)

    registry.register(FIND_FILES_SCHEMA, _find_files)
