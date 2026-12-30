"""Resolve the path a tool call names, including the aliases people type.

``Desktop``, ``Downloads`` and ``Documents`` mean the home folder's copy unless the
current folder has one, and a name the operating system cannot use is refused here so
every tool says the same thing about it.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from hachi.core.errors import HachiError

_HOME_ALIAS_NAMES = {"desktop", "downloads", "documents"}
_SHOWN_NAME_CHARS = 80
_TOO_LARGE_TO_WRITE = (
    "Permission Denied: Content exceeds configured max_file_size_mb. "
    "Split the file or increase the limit in device-permissions.og."
)


class UnusableNameError(HachiError):
    """No file or folder can have the name that a tool call gives."""

    def __init__(self, name: str, reason: object) -> None:
        shown = name if len(name) <= _SHOWN_NAME_CHARS else f"{name[:_SHOWN_NAME_CHARS]}..."
        super().__init__(
            f"{shown!r} can't be used as a name: {reason}", code="tools.name", http_status=422
        )


def _normalize_user_path(raw_path: str) -> Path:
    """Resolve paths with friendly aliases like 'Desktop' to user home folders.

    Raises:
        UnusableNameError: If the operating system can't use the path.
    """
    try:
        target = _find_place(raw_path)
        # Those three are for the caller to find out, after its permission check.
        with contextlib.suppress(FileNotFoundError, NotADirectoryError, PermissionError):
            os.lstat(target)
    except (OSError, RuntimeError, ValueError) as exc:
        raise UnusableNameError(raw_path, exc) from exc
    return target


def _find_place(raw_path: str) -> Path:
    raw = raw_path.strip()
    if not raw:
        return Path(raw_path).resolve()

    if raw.startswith("~"):
        return Path(raw).expanduser().resolve()

    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate.resolve()

    parts = [part for part in candidate.parts if part and part != "."]
    if parts and parts[0].lower() in _HOME_ALIAS_NAMES:
        home_candidate = Path.home().joinpath(*parts)
        cwd_candidate = Path.cwd().joinpath(*parts)
        if home_candidate.exists() or not cwd_candidate.exists():
            return home_candidate.resolve()

    return candidate.resolve()
