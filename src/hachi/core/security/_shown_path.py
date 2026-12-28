"""Name one of Hachi's own files in a sentence for a person."""

from __future__ import annotations

from pathlib import Path


def shown_path(path: Path) -> str:
    """Return *path*, shortened with ``~`` when it is in the home folder."""
    try:
        return f"~/{path.relative_to(Path.home())}"
    except ValueError:
        return str(path)
