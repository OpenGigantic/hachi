"""Keep plain text out of files that need another format, such as a Word document."""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

_PAGE = "Save it as .html instead, which Word opens and a browser can print as a PDF"
_TABLE = "Save it as .csv instead, which Excel opens"
_INSTEAD: Mapping[str, str] = MappingProxyType(
    {
        **dict.fromkeys((".doc", ".docx", ".odt", ".pages", ".pdf", ".epub"), _PAGE),
        **dict.fromkeys((".xls", ".xlsx", ".xlsm", ".ods", ".numbers"), _TABLE),
        **dict.fromkeys((".ppt", ".pptx", ".odp", ".zip"), ""),
        **dict.fromkeys((".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic"), ""),
        **dict.fromkeys((".mp3", ".wav", ".m4a", ".mp4", ".mov"), ""),
    }
)


def find_format_problem(path: Path) -> str | None:
    """Return why a file with this name can't hold plain text, or None if it can."""
    suffix = path.suffix.lower()
    if suffix not in _INSTEAD:
        return None
    problem = f"A {suffix} file isn't plain text, and this tool writes only plain text."
    advice = _INSTEAD[suffix]
    return f"{problem} {advice}, and tell the user so." if advice else problem
