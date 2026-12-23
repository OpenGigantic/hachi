"""Find files by name or by what is in them, in the folders that the user opened to Hachi."""

from __future__ import annotations

import fnmatch
import os
import stat
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any

from hachi.core.security import InteractivePermissionGate, guard_untrusted
from hachi.core.storage import (
    UnreadableFileError,
    is_document,
    read_lines,
    resolve_media_type,
)
from hachi.tools._search_text import fold, plain_line, read_patterns, split_words
from hachi.tools.os_tools import UnusableNameError, _normalize_user_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import IO

    from hachi.core.agent import ToolRegistry
    from hachi.core.security import PermissionGate

_MOST_SECONDS = 20
_MOST_SHOWN = 30
_MOST_LINES = 3
_LINE_CHARS = 200
_SKIPPED_FOLDERS = frozenset({"node_modules", "__pycache__"})
_OFFICE_SUFFIXES = frozenset(
    {".pptx", ".ppt", ".key", ".pages", ".numbers", ".odt", ".ods", ".odp", ".epub", ".msg"}
)
# macOS sets this flag on an iCloud file that isn't on this computer. Reading would download it.
_NOT_DOWNLOADED = 0x40000000
_LISTING_SHARE = 0.5
_PROGRAM_FILES = "They hold parts of programs, like node_modules. Name one as folder to search it."
# Reading a document can't be stopped halfway, so a very large one could use up all the time.
_MOST_DOCUMENT_BYTES = 20 * 1024 * 1024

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


class _NotSearchedError(UnreadableFileError):
    """The search leaves a file out. The message says why."""


@dataclass(frozen=True)
class _File:
    path: Path
    info: os.stat_result

    @property
    def is_folder(self) -> bool:
        return stat.S_ISDIR(self.info.st_mode)


@dataclass(frozen=True)
class _Match:
    file: _File
    lines: tuple[str, ...] = ()


@dataclass
class _Search:
    """One search: what it looks for, and what it had to leave out so far."""

    words: tuple[str, ...]
    patterns: tuple[str, ...]
    may: Callable[[Path, str], bool]
    started: float
    left_out: Counter[tuple[str, str]] = field(default_factory=Counter)
    is_late: bool = False

    def has_time(self, share: float = 1.0) -> bool:
        """Return whether less than *share* of the time has passed."""
        has_time = monotonic() - self.started < _MOST_SECONDS * share
        self.is_late = self.is_late or not has_time
        return has_time

    def fits(self, name: str) -> bool:
        """Return whether the name of a file or a folder fits one of the patterns."""
        folded = fold(name)
        return any(fnmatch.fnmatchcase(folded, pattern) for pattern in self.patterns)

    def match(self, file: _File) -> _Match | None:
        """Return the match if the words are in the file's name and text, else None."""
        name = fold(file.path.name)
        missing = [word for word in self.words if word not in name]
        if not missing:
            return _Match(file) if self.may(file.path, "list") else None
        if file.is_folder or not self.has_time():
            return None
        try:
            return self._match_text(file, missing)
        except _NotSearchedError as exc:
            reason = str(exc)
        except UnreadableFileError as exc:
            suffix = file.path.suffix.lower()
            reason = "They hold no text, like pictures."
            if is_document(resolve_media_type(file.path.name)):
                reason = str(exc)
            elif suffix in _OFFICE_SUFFIXES:
                reason = f"Hachi can't read {suffix} files yet."
        except OSError:
            reason = "They couldn't be opened."
        self.left_out["file", reason] += 1
        return None

    def _match_text(self, file: _File, missing: list[str]) -> _Match | None:
        absent = set(missing)
        found: list[str] = []
        suffix = file.path.suffix.lower()
        for line in (plain_line(raw, suffix) for raw in self._read_lines(file)):
            folded = fold(line)
            here = [word for word in missing if word in folded]
            if here and len(found) < _MOST_LINES:
                found.append(_shorten(line, missing))
            absent.difference_update(here)
            if not absent and len(found) == _MOST_LINES:
                break
            if not self.has_time():
                break
        return None if absent else _Match(file, tuple(found))

    def _read_lines(self, file: _File) -> Iterator[str]:
        media_type = resolve_media_type(file.path.name)
        if getattr(file.info, "st_flags", 0) & _NOT_DOWNLOADED:
            raise _NotSearchedError("They are only in iCloud.")
        if not self.may(file.path, "read"):
            raise _NotSearchedError("They are over the size limit in Hachi's permissions.")
        if is_document(media_type) and file.info.st_size > _MOST_DOCUMENT_BYTES:
            raise _NotSearchedError("They are large documents. Read one by its path.")
        with _open(file) as data:
            yield from read_lines(data, media_type)


def _open(file: _File) -> IO[bytes]:
    """Open the file that was found, and not a link that has taken its place since."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    data = os.fdopen(os.open(file.path, flags), "rb")
    # Windows doesn't give an open file the same identity as its path in every version.
    if os.name != "nt" and not os.path.samestat(os.fstat(data.fileno()), file.info):
        data.close()
        raise OSError("Another file is there now.")
    return data


def _shorten(line: str, words: list[str]) -> str:
    start = min((at for word in words if (at := fold(line).find(word)) >= 0), default=0)
    return line[max(0, start - _LINE_CHARS // 4) :][:_LINE_CHARS].strip()


def _is_shown(path: Path, info: os.stat_result) -> bool:
    """Return whether a file manager shows the file or folder."""
    is_hidden = getattr(info, "st_flags", 0) & stat.UF_HIDDEN
    is_hidden = is_hidden or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN
    return not is_hidden and not path.name.startswith(".")


def _list_entries(folder: str, names: list[str]) -> Iterator[_File]:
    """Yield the entries that the user can see."""
    for name in sorted(names):
        path = Path(folder, name)
        try:
            info = path.lstat()
        except OSError:
            continue  # It was deleted a moment ago.
        if _is_shown(path, info):
            yield _File(path, info)


def _list_files(folder: Path, search: _Search) -> Iterator[_File]:
    """Yield the files and folders in *folder* whose names fit, without following a link.

    The gate decides about each folder here, and about a file only when it matches or is read.
    """

    def _count(_error: OSError) -> None:
        search.left_out["folder", "They couldn't be opened."] += 1

    for place, folders, names in os.walk(folder, onerror=_count):
        kept = [name for name in folders if name not in _SKIPPED_FOLDERS]
        if len(kept) < len(folders):
            search.left_out["folder", _PROGRAM_FILES] += len(folders) - len(kept)
        opened = [entry for entry in _list_entries(place, kept) if search.may(entry.path, "list")]
        folders[:] = [entry.path.name for entry in opened]
        yield from (entry for entry in opened if entry.is_folder and search.fits(entry.path.name))
        for file in _list_entries(place, [name for name in names if search.fits(name)]):
            if stat.S_ISREG(file.info.st_mode):
                yield file
            # The rest of the time is for reading what was found.
            if not search.has_time(_LISTING_SHARE):
                return
        if not search.has_time(_LISTING_SHARE):
            return


def _is_slow_to_read(file: _File) -> bool:
    return is_document(resolve_media_type(file.path.name))


def _describe(match: _Match) -> str:
    info = match.file.info
    changed = datetime.fromtimestamp(info.st_mtime).astimezone().strftime("%Y-%m-%d %H:%M")
    size = "folder" if match.file.is_folder else f"{info.st_size:,} bytes"
    lines = [f"{match.file.path} ({size}, changed {changed})"]
    return "\n".join([*lines, *(f"  | {line}" for line in match.lines)])


def _report(matches: list[_Match], folders: list[Path], search: _Search) -> str:
    where = ", ".join(str(folder) for folder in folders)
    in_folders = sum(match.file.is_folder for match in matches)
    counted = {"file": len(matches) - in_folders, "folder": in_folders}
    counts = [f"{number} {kind}{'s' * (number != 1)}" for kind, number in counted.items() if number]
    count = f"Found {' and '.join(counts)}" if counts else "No files found"
    more = f" Only the {_MOST_SHOWN} newest are listed." if len(matches) > _MOST_SHOWN else ""
    newest = sorted(matches, key=lambda match: match.file.info.st_mtime, reverse=True)
    parts = [f"{count} in {where}.{more}", *(_describe(match) for match in newest[:_MOST_SHOWN])]
    for (kind, reason), number in search.left_out.most_common():
        parts.append(f"Not searched: {number} {kind}{'s' * (number != 1)}. {reason}")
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
    patterns = read_patterns(name)
    if not split_words(words) and not name.strip():
        return "Error: Give words, a name, or both."
    if any("/" in pattern or "\\" in pattern for pattern in patterns):
        return "Error: A name can't hold a folder. Give the folder as folder, and the name alone."
    look = gate.preview_path if isinstance(gate, InteractivePermissionGate) else gate.check_path
    is_approved = False
    if folder.strip():
        try:
            named = _normalize_user_path(folder)
        except UnusableNameError as exc:
            return f"Error: {exc}"
        is_approved = not look(str(named), "read").allowed
        verdict = gate.check_path(str(named), "read")
        if not verdict.allowed:
            return f"Permission Denied: {verdict.reason}"
        if not named.is_dir():
            return f"Error: '{named}' isn't a folder."
        folders = [named]
    else:
        opened = {path.resolve(): None for path in gate.get_allowed_paths() if path.is_dir()}
        folders = [path for path in opened if not any(other in path.parents for other in opened)]

    def _may(path: Path, operation: str) -> bool:
        verdict = look(str(path), operation)
        # What a person approved covers the places in that folder that an approval can open.
        return verdict.allowed or (is_approved and not verdict.final)

    search = _Search(
        words=split_words(words),
        patterns=patterns,
        may=_may,
        started=monotonic(),
    )
    files = [file for start in folders for file in _list_files(start, search)]
    found = (search.match(file) for file in sorted(files, key=_is_slow_to_read))
    matches = [match for match in found if match is not None]
    return guard_untrusted(_report(matches, folders, search), source="file search")[0]


def register_file_search(
    registry: ToolRegistry, gate: PermissionGate | InteractivePermissionGate
) -> None:
    """Add ``find_files`` to *registry*, limited by *gate*."""

    def _find_files(words: str = "", name: str = "", folder: str = "") -> str:
        return find_files(gate, words, name, folder)

    registry.register(FIND_FILES_SCHEMA, _find_files)
