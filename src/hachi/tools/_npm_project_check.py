"""Find what npm reads without being told, so that it stays inside the allowed folders.

``npm ls`` looks for a project in every folder above the working folder, and describes the
packages that the links in ``node_modules`` lead to.
"""

from __future__ import annotations

import json
import posixpath
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.errors import PermissionDeniedError

if TYPE_CHECKING:
    from collections.abc import Iterator

_MANIFEST = "package.json"
_READ_WITH_IT = (_MANIFEST, "package-lock.json", "npm-shrinkwrap.json", "node_modules")


def places_npm_reads(folder: Path) -> Iterator[Path]:
    """Yield every place that npm would read from in *folder* besides the project's own files.

    A place comes before anything that is found through it, so a caller can stop there.
    """
    project: Path | None = None
    for parent in (folder, *folder.parents):
        workspaces = _workspaces(parent)
        if project is None and (
            (parent / _MANIFEST).exists() or (parent / "node_modules").is_dir()
        ):
            project = parent
            yield parent
        elif workspaces:
            yield parent
        yield from workspaces
    if project is not None:
        yield from _linked_packages(project)


def _workspaces(folder: Path) -> list[Path]:
    """Return the folders that the project in *folder* names as its workspaces.

    Raises:
        PermissionDeniedError: If Hachi can't tell which folders these are.
    """
    try:
        manifest = json.loads((folder / _MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    named = manifest.get("workspaces") if isinstance(manifest, dict) else None
    patterns = named.get("packages") if isinstance(named, dict) else named
    if not isinstance(patterns, list):
        return []
    # As npm does, read a pattern from the project's folder even if it starts with a slash.
    relative = [
        posixpath.normpath(str(pattern).lstrip("/").replace("**", "*")) for pattern in patterns
    ]
    try:
        # A pattern can name the project itself, which `glob` doesn't take (BB-521).
        found = [match for name in relative if name != "." for match in folder.glob(name)]
    except (NotImplementedError, ValueError) as exc:
        raise PermissionDeniedError(f"Hachi can't read the workspaces of '{folder}'.") from exc
    return [match.resolve() for match in found]


def _linked_packages(project: Path) -> Iterator[Path]:
    """Yield where the links in the packages of *project* lead."""
    pending = [project]
    seen = {project}
    while pending:
        package = pending.pop()
        for name in _READ_WITH_IT:
            if (package / name).is_symlink():
                yield (package / name).resolve()
        for entry in _packages_in(package / "node_modules"):
            place = entry.resolve()
            if place in seen:
                continue
            seen.add(place)
            if entry.is_symlink() or entry.parent.is_symlink():
                yield place
            pending.append(place)


def _packages_in(modules: Path) -> Iterator[Path]:
    try:
        entries = sorted(modules.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name.startswith("@"):
            yield from _packages_in(entry)
        elif not entry.name.startswith("."):
            yield entry
