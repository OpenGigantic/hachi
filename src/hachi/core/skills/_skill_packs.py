"""Copy the bundled skills into the user's folder, and keep the unchanged copies up to date."""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.storage import atomic_write_chunks

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class OptionalSkillPack:
    pack_id: str
    directories: tuple[str, ...] = ()
    files: tuple[str, ...] = ()
    required_capability: str = ""
    description: str = ""


@dataclass(frozen=True, slots=True)
class SkillPackManifest:
    core_files: tuple[str, ...] = ()
    core_directories: tuple[str, ...] = ()
    optional_packs: dict[str, OptionalSkillPack] = field(default_factory=dict)

    def pack_for_capability(self, capability_id: str) -> OptionalSkillPack | None:
        for pack in self.optional_packs.values():
            if pack.required_capability == capability_id:
                return pack
        return None


def _default_skills_root() -> Path:
    return Path(__file__).parents[2] / "default_skills"


def _manifest_path() -> Path:
    return _default_skills_root() / "manifest.json"


def load_skill_pack_manifest(manifest_path: Path | None = None) -> SkillPackManifest:
    path = manifest_path or _manifest_path()
    if not path.exists():
        return SkillPackManifest()

    payload = json.loads(path.read_text(encoding="utf-8"))

    core = payload.get("core", {}) if isinstance(payload, dict) else {}
    optional_raw = payload.get("optional_packs", {}) if isinstance(payload, dict) else {}

    optional: dict[str, OptionalSkillPack] = {}
    if isinstance(optional_raw, dict):
        for pack_id, value in optional_raw.items():
            if not isinstance(value, dict):
                continue
            optional[pack_id] = OptionalSkillPack(
                pack_id=str(pack_id),
                directories=tuple(str(x) for x in value.get("directories", []) if str(x).strip()),
                files=tuple(str(x) for x in value.get("files", []) if str(x).strip()),
                required_capability=str(value.get("required_capability", "")),
                description=str(value.get("description", "")),
            )

    return SkillPackManifest(
        core_files=tuple(str(x) for x in core.get("files", []) if str(x).strip()),
        core_directories=tuple(str(x) for x in core.get("directories", []) if str(x).strip()),
        optional_packs=optional,
    )


def _read_versions(source_root: Path) -> dict[str, list[str]]:
    """Return the hashes of every version that each bundled skill has had, by its path."""
    file = source_root / "versions.json"
    if not file.exists():
        return {}
    versions: dict[str, list[str]] = json.loads(file.read_text(encoding="utf-8"))
    return versions


def hash_skill(content: bytes) -> str:
    """Return the hash of a skill as ``versions.json`` lists it, whatever its line ends are."""
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()


def _copy_skill(source: Path, copy: Path, versions: Collection[str]) -> None:
    """Copy a bundled skill, unless the copy that is there isn't one of its *versions*."""
    if not copy.exists():
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, copy)
        return
    content, former = source.read_bytes(), copy.read_bytes()
    if former == content or hash_skill(former) not in versions:
        return
    file = copy.resolve()  # A link to the copy stays a link.
    digest = hashlib.sha256(content).hexdigest()
    atomic_write_chunks(file, [content], sha256=digest, mode=file.stat().st_mode & 0o777)
    logger.info("Updated the bundled skill %s", copy)


def update_bundled_skill(name: str, copy: Path, source_root: Path | None = None) -> None:
    """Bring a copy of a bundled skill up to date, unless somebody changed it.

    Without a copy nothing happens, because Hachi then loads the skill from the package. A
    copy that can't be read or written stays as it is.

    Args:
        name: The path of the skill below the bundled skills, such as ``general/weather.og``.
        copy: Where the copy would be.
        source_root: The bundled skills.
    """
    root = source_root or _default_skills_root()
    if not copy.exists():
        return
    try:
        _copy_skill(root / name, copy, _read_versions(root).get(name, ()))
    except OSError:
        logger.warning("The skill %s can't be updated", copy, exc_info=True)


def update_bundled_skills(target_skills_dir: Path, source_root: Path | None = None) -> None:
    """Bring the copies of all bundled skills up to date, except the ones somebody changed."""
    for name in _read_versions(source_root or _default_skills_root()):
        update_bundled_skill(name, target_skills_dir / name, source_root)


def find_changed_skills(target_skills_dir: Path, source_root: Path | None = None) -> list[str]:
    """Return the names of the bundled skills whose copy somebody changed.

    Updates of Hachi don't reach these copies.
    """
    versions = _read_versions(source_root or _default_skills_root())
    copies = {name: target_skills_dir / name for name in versions}
    return [
        name
        for name, copy in copies.items()
        if copy.exists() and hash_skill(copy.read_bytes()) not in versions[name]
    ]


def _copy_relative_entries(
    source_root: Path, target_root: Path, entries: Sequence[str]
) -> list[Path]:
    """Copy bundled files and folders, but leave the copies that somebody changed."""
    versions = _read_versions(source_root)
    copied: list[Path] = []
    for rel in entries:
        src = source_root / rel
        dst = target_root / rel
        if not src.exists():
            continue
        files = [file for file in src.rglob("*") if file.is_file()] if src.is_dir() else [src]
        for file in files:
            name = file.relative_to(source_root)
            _copy_skill(file, target_root / name, versions.get(name.as_posix(), ()))
        copied.append(dst)
    return copied


def install_core_skill_packs(
    target_skills_dir: Path, source_root: Path | None = None
) -> list[Path]:
    source = source_root or _default_skills_root()
    manifest = load_skill_pack_manifest(source / "manifest.json")
    entries = [*manifest.core_files, *manifest.core_directories]
    return _copy_relative_entries(source, target_skills_dir, entries)


def install_skill_pack(
    pack_id: str, target_skills_dir: Path, source_root: Path | None = None
) -> list[Path]:
    source = source_root or _default_skills_root()
    manifest = load_skill_pack_manifest(source / "manifest.json")
    pack = manifest.optional_packs.get(pack_id)
    if not pack:
        return []

    entries = [*pack.files, *pack.directories]
    return _copy_relative_entries(source, target_skills_dir, entries)


def ensure_enabled_skill_packs(
    target_skills_dir: Path, enabled_capabilities: Sequence[str], source_root: Path | None = None
) -> dict[str, list[Path]]:
    source = source_root or _default_skills_root()
    manifest = load_skill_pack_manifest(source / "manifest.json")
    installed: dict[str, list[Path]] = {}
    enabled = set(enabled_capabilities)

    for pack_id, pack in manifest.optional_packs.items():
        if pack.required_capability and pack.required_capability not in enabled:
            continue
        entries = [*pack.files, *pack.directories]
        installed[pack_id] = _copy_relative_entries(source, target_skills_dir, entries)

    return installed
