"""Community Skill Pack installer.

Lets users share and install `.og` skill packs from GitHub repos or direct URLs.

Pack resolution order
----------------------
1. ``user/repo`` shorthand  → GitHub archive tarball
   ``https://codeload.github.com/{user}/{repo}/tar.gz/{ref}``
2. Full ``https://...`` URL ending in ``.tar.gz`` / ``.zip``  → direct download
3. Full ``https://...`` URL ending in ``.og``  → single-skill install
4. Local ``/path/to/dir``  → directory copy (no HTTP)

Pack format (optional ``pack.json`` at repo root)
---------------------------------------------------
::

    {
      "name": "devops",
      "description": "DevOps automation skills",
      "version": "1.2.0",
      "author": "alice",
      "license": "MIT"
    }

If ``pack.json`` is absent the pack name is derived from the URL and all ``.og``
files in the root are installed.

Installed layout
-----------------
Each pack lives under ``<skills_dir>/packs/<name>/``.  The SkillEngine's
``load_directory`` recurse=True picks them up automatically.
"""

from __future__ import annotations

import io
import json
import re
import shutil
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

from hachi.core.security import (
    ArchiveSecurityError,
    ValidationResult,
    fetch_pinned_bytes,
    validate_outbound_url,
)

# ---------------------------------------------------------------------------
# Public data types
# ---------------------------------------------------------------------------

_GITHUB_HOST = "https://github.com"
_GITHUB_RAW_HOST = "https://raw.githubusercontent.com"


@dataclass
class PackInfo:
    """Metadata about an installed skill pack.

    Attributes:
        name: Pack identifier (directory name under ``packs/``).
        source: Original URL or ``user/repo`` spec used to install.
        installed_path: Absolute path of the pack directory.
        file_count: Number of ``.og`` files currently in the pack.
        version: Version string from ``pack.json``, or ``""`` if absent.
        description: Human description from ``pack.json``, or ``""``.
    """

    name: str
    source: str
    installed_path: Path
    file_count: int
    version: str = ""
    description: str = ""


@dataclass
class _FetchResult:
    """Internal transfer type: raw bytes and the guessed archive format."""

    data: bytes
    format: str  # "tar.gz", "zip", "og", "dir"
    pack_name: str
    source: str
    meta: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# URL / spec helpers
# ---------------------------------------------------------------------------

_GITHUB_SHORTHAND = re.compile(r"^[\w.-]+/[\w.-]+(?:@[\w/.-]+)?$")
_GITHUB_ARCHIVE = re.compile(r"^https://github\.com/([^/]+/[^/]+)/archive/(.+)\.(tar\.gz|zip)$")


def _parse_shorthand(spec: str) -> tuple[str, str, str]:
    """Parse ``user/repo[@ref]`` → (user, repo, ref).

    Default ref is ``main``.
    """
    ref = "main"
    base, _, tail = spec.partition("@")
    if tail:
        ref = tail
    parts = base.split("/", 1)
    return parts[0], parts[1], ref


def _github_archive_url(user: str, repo: str, ref: str) -> str:
    return f"{_GITHUB_HOST}/{user}/{repo}/archive/{ref}.tar.gz"


def _direct_url(url: str) -> str:
    """Return where a GitHub archive link redirects to, or any other URL unchanged."""
    return _GITHUB_ARCHIVE.sub(r"https://codeload.github.com/\1/\3/\2", url)


def _derive_pack_name(url: str) -> str:
    """Guess a pack name from a URL or spec."""
    # GitHub shorthand: user/repo → repo name (strip @ref)
    if _GITHUB_SHORTHAND.match(url):
        base = url.split("@")[0]
        return base.split("/")[1]
    # Local path (Windows backslashes or absolute Unix): use Path.name
    local = Path(url)
    if local.exists():
        name = local.name
        for suffix in (".tar.gz", ".tgz", ".zip", ".og"):
            if name.endswith(suffix):
                name = name[: -len(suffix)]
        return name or "unnamed"
    # Strip trailing slashes / .git for URLs
    cleaned = url.rstrip("/").removesuffix(".git")
    # Last path component, without extension cluster
    last = cleaned.rsplit("/", 1)[-1]
    # Remove archive suffixes
    for suffix in (".tar.gz", ".tgz", ".zip", ".og"):
        if last.endswith(suffix):
            last = last[: -len(suffix)]
    return last or "unnamed"


def _validate_url(url: str) -> ValidationResult:
    """Raise ValueError if the URL is blocked by net_guard, else return ValidationResult."""
    result = validate_outbound_url(url)
    if not result.ok:
        raise ValueError(f"URL blocked by security policy: {result.reason}")
    return result


# Download helpers (injectable for tests)


def _default_fetcher(url: str, net_result: ValidationResult | None = None) -> bytes:
    """Download *url* over a pinned-IP GET with follow_redirects=False (BB-367)."""
    return fetch_pinned_bytes(url, net_result, timeout=30.0)


# ---------------------------------------------------------------------------
# Archive extraction helpers
# ---------------------------------------------------------------------------

# Archive resource caps (zip-bomb / tar-bomb guards). Same intent as
# archive_safety.safe_extract's defaults.
_MAX_ARCHIVE_FILES = 10_000
_MAX_ARCHIVE_TOTAL_BYTES = 500 * 1024 * 1024  # 500 MiB uncompressed
_MAX_ARCHIVE_COMPRESSION_RATIO = 1000  # per-member bomb guard (files > 1 MB)


def _is_absolute_archive_path(path_str: str) -> bool:
    """Return True for POSIX, UNC, or Windows drive-rooted archive paths."""
    return (
        path_str.startswith(("/", "\\"))
        or Path(path_str).is_absolute()
        or PureWindowsPath(path_str).is_absolute()
    )


def _resolve_pack_dir(packs_root: Path, name: str) -> Path:
    """Resolve a single-component pack directory strictly inside *packs_root*."""
    cleaned = (name or "").strip()
    if not cleaned or cleaned in {".", ".."} or "/" in cleaned or "\\" in cleaned:
        raise ValueError(f"Invalid pack name: {name!r}")
    root_resolved = packs_root.resolve()
    candidate = (packs_root / cleaned).resolve()
    if candidate == root_resolved or not candidate.is_relative_to(root_resolved):
        raise ValueError(f"Invalid pack name: {name!r}")
    return candidate


def _single_top_level_prefix(names: list[str]) -> str:
    """Return '<dir>/' when every file shares one top folder, else ''."""
    non_empty = [n for n in names if n and not n.endswith("/")]
    if not non_empty:
        return ""
    if any("/" not in n or _is_absolute_archive_path(n) for n in non_empty):
        return ""
    top_dirs = {n.split("/", 1)[0] for n in non_empty}
    if len(top_dirs) != 1:
        return ""
    top = top_dirs.pop()
    return "" if top in {".", ".."} else f"{top}/"


def _validate_tar_member(
    member: tarfile.TarInfo,
    rel: str,
    dest: Path,
    dest_resolved: Path,
) -> None:
    """Reject unsafe tar member types and path-traversal targets."""
    if member.issym():
        raise ArchiveSecurityError(
            f"Archive member {member.name!r} is a symlink. Extraction aborted."
        )
    if member.islnk():
        raise ArchiveSecurityError(
            f"Archive member {member.name!r} is a hardlink. Extraction aborted."
        )
    if member.ischr() or member.isblk() or member.isfifo():
        raise ArchiveSecurityError(
            f"Archive member {member.name!r} has an unsafe device type. Extraction aborted."
        )
    for raw in (member.name, rel):
        if not raw:
            continue
        if _is_absolute_archive_path(raw) or ".." in raw.replace("\\", "/").split("/"):
            raise ArchiveSecurityError(
                f"Archive member {member.name!r} (stripped: {rel!r}) contains an illegal "
                "path component. Extraction aborted."
            )
    candidate = (dest / rel).resolve()
    if not candidate.is_relative_to(dest_resolved):
        raise ArchiveSecurityError(
            f"Archive member {member.name!r} (stripped: {rel!r}) would escape "
            f"destination directory {dest_resolved}. Extraction aborted."
        )


def _extract_tar(data: bytes, dest: Path) -> list[Path]:
    """Extract a .tar.gz archive into ``dest``, returning installed .og paths.

    Strips the common single top-level prefix that GitHub archives include
    (e.g. ``{repo}-{ref}/``) and copies only ``.og`` and ``pack.json`` files.

    Security: validates member count, cumulative uncompressed byte limit, member
    types, and destination containment before writing any files.
    """
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        members = tf.getmembers()
        if not members:
            return []
        if len(members) > _MAX_ARCHIVE_FILES:
            raise ArchiveSecurityError(
                f"Archive exceeds maximum member count ({_MAX_ARCHIVE_FILES}). "
                "Extraction aborted to prevent tar-bomb."
            )

        prefix = _single_top_level_prefix([m.name for m in members if not m.isdir()])
        dest_resolved = dest.resolve()
        total_bytes = 0
        subset: list[tuple[tarfile.TarInfo, tarfile.TarInfo]] = []
        for member in members:
            if member.size < 0:
                raise ArchiveSecurityError(
                    f"Archive member {member.name!r} has a negative size. Extraction aborted."
                )
            total_bytes += member.size
            if total_bytes > _MAX_ARCHIVE_TOTAL_BYTES:
                raise ArchiveSecurityError(
                    f"Archive cumulative size exceeds {_MAX_ARCHIVE_TOTAL_BYTES} bytes. "
                    "Extraction aborted to prevent tar-bomb."
                )

            rel = (
                member.name[len(prefix) :]
                if prefix and member.name.startswith(prefix)
                else member.name
            )
            _validate_tar_member(member, rel, dest, dest_resolved)

            if member.isdir() or not rel or (not rel.endswith(".og") and rel != "pack.json"):
                continue

            # Clone the TarInfo with the stripped path so writes stay cleanly scoped.
            copy = tarfile.TarInfo(name=rel)
            copy.size = member.size
            copy.mtime = member.mtime
            copy.mode = member.mode & 0o777
            copy.type = member.type
            subset.append((copy, member))

        dest.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        for copy, original in subset:
            target = dest / copy.name
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(original)
            if src is not None:
                target.write_bytes(src.read())
                if copy.name.endswith(".og"):
                    written.append(target)
    return written


def _extract_zip(data: bytes, dest: Path) -> list[Path]:
    """Extract a .zip archive into ``dest``, returning installed .og paths.

    Security: every member is validated against path traversal (absolute
    paths, ``..`` components, and resolved-destination escape) and zip-bomb
    resource caps are enforced, mirroring the tar path's
    :func:`~hachi.core.security.safe_extract`.
    """
    written: list[Path] = []
    dest_resolved = dest.resolve()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ARCHIVE_FILES:
            raise ArchiveSecurityError(
                f"Archive exceeds maximum member count ({_MAX_ARCHIVE_FILES}). "
                "Extraction aborted to prevent zip-bomb."
            )

        names = [i.filename for i in infos]
        prefix = _single_top_level_prefix(names)

        total_bytes = 0
        for info in infos:
            name = info.filename

            # --- zip-bomb: cumulative size + per-member compression ratio ---
            total_bytes += info.file_size
            if total_bytes > _MAX_ARCHIVE_TOTAL_BYTES:
                raise ArchiveSecurityError(
                    f"Archive cumulative size exceeds {_MAX_ARCHIVE_TOTAL_BYTES} bytes. "
                    "Extraction aborted to prevent zip-bomb."
                )
            if (
                info.file_size > 1_000_000
                and info.compress_size > 0
                and info.file_size / info.compress_size > _MAX_ARCHIVE_COMPRESSION_RATIO
            ):
                raise ArchiveSecurityError(
                    f"Archive member {name!r} has a suspicious compression ratio. "
                    "Extraction aborted to prevent zip-bomb."
                )

            if name.endswith("/"):  # directory entry
                continue

            rel = name
            if prefix and rel.startswith(prefix):
                rel = rel[len(prefix) :]
            if not rel:
                continue
            if not rel.endswith(".og") and rel != "pack.json":
                continue

            # --- path traversal: validate the (prefix-stripped) write target ---
            if _is_absolute_archive_path(rel) or ".." in rel.replace("\\", "/").split("/"):
                raise ArchiveSecurityError(
                    f"Archive member {name!r} (stripped: {rel!r}) contains an illegal "
                    "path component. Extraction aborted."
                )
            target = dest / rel
            if not target.resolve().is_relative_to(dest_resolved):
                raise ArchiveSecurityError(
                    f"Archive member {name!r} (stripped: {rel!r}) would escape "
                    f"destination directory {dest_resolved}. Extraction aborted."
                )

            remaining = _MAX_ARCHIVE_TOTAL_BYTES - (total_bytes - info.file_size)
            member_bytes = _read_zip_member_bounded(zf, info, remaining)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(member_bytes)
            if rel.endswith(".og"):
                written.append(target)
    return written


def _read_zip_member_bounded(
    zf: zipfile.ZipFile, info: zipfile.ZipInfo, remaining_bytes: int
) -> bytes:
    """Read a zip member without trusting the declared header size."""
    with zf.open(info) as stream:
        data = stream.read(max(remaining_bytes, 0) + 1)
    if len(data) > remaining_bytes:
        raise ArchiveSecurityError(
            f"Archive member {info.filename!r} exceeded {_MAX_ARCHIVE_TOTAL_BYTES} bytes "
            "during decompression. Extraction aborted to prevent zip-bomb."
        )
    return data


def _assert_safe_local_file(path: Path, source_resolved: Path) -> None:
    """Reject symlinks or files resolving outside *source_resolved*."""
    if path.is_symlink() or not path.resolve().is_relative_to(source_resolved):
        raise ArchiveSecurityError(
            f"Local pack file {path} is a symlink or resolves outside {source_resolved}."
        )


def _install_local_dir(source: Path, dest: Path) -> list[Path]:
    """Copy .og files from a local directory into ``dest``."""
    source_resolved = source.resolve()
    written: list[Path] = []
    for og in source.rglob("*.og"):
        _assert_safe_local_file(og, source_resolved)
        rel = og.relative_to(source)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(og, target)
        written.append(target)
    # Copy pack.json if present
    pj = source / "pack.json"
    if pj.exists() or pj.is_symlink():
        _assert_safe_local_file(pj, source_resolved)
        shutil.copy2(pj, dest / "pack.json")
    return written


def _read_pack_meta(pack_dir: Path) -> dict[str, Any]:
    """Read pack.json from an installed pack directory."""
    pj = pack_dir / "pack.json"
    if not pj.exists():
        return {}
    try:
        meta: dict[str, Any] = json.loads(pj.read_text(encoding="utf-8"))
        return meta
    except (json.JSONDecodeError, OSError):
        return {}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _finalize_pack_dir(
    packs_root: Path,
    dest: Path,
    pack_name: str,
    *,
    replace_existing: bool,
) -> tuple[Path, str, dict[str, Any]]:
    """Apply canonical name from pack.json safely under *packs_root*."""
    meta = _read_pack_meta(dest)
    effective_name = str(meta.get("name", pack_name))
    if effective_name != pack_name:
        new_dest = _resolve_pack_dir(packs_root, effective_name)
        if dest != new_dest:
            if replace_existing and new_dest.exists():
                shutil.rmtree(new_dest)
            shutil.move(str(dest), str(new_dest))
            dest = new_dest
    return dest, effective_name, meta


def install_pack(
    spec: str,
    skills_dir: Path,
    *,
    fetcher: Any = None,
) -> PackInfo:
    """Install a community skill pack.

    Args:
        spec: A ``user/repo`` shorthand, full archive URL, raw ``.og`` URL,
              or local directory path.
        skills_dir: The user's skills directory (e.g. ``~/.hachi/skills``).
        fetcher: Optional injectable downloader ``(url: str) -> bytes`` for
                 offline testing.  Defaults to :func:`_default_fetcher`.

    Returns:
        :class:`PackInfo` describing what was installed.

    Raises:
        ValueError: URL blocked by security policy or unsupported format.
        FileNotFoundError: Local path does not exist.
    """
    pack_name = _derive_pack_name(spec)
    packs_root = skills_dir / "packs"

    # --- Local directory ---
    local = Path(spec)
    if local.exists() and local.is_dir():
        dest = _resolve_pack_dir(packs_root, pack_name)
        dest.mkdir(parents=True, exist_ok=True)
        written = _install_local_dir(local, dest)
        dest, effective_name, meta = _finalize_pack_dir(
            packs_root,
            dest,
            pack_name,
            replace_existing=False,
        )
        return PackInfo(
            name=effective_name,
            source=spec,
            installed_path=dest,
            file_count=len(written),
            version=str(meta.get("version", "")),
            description=str(meta.get("description", "")),
        )

    # --- Remote URL ---
    archive_url = spec
    if _GITHUB_SHORTHAND.match(spec):
        user, repo, ref = _parse_shorthand(spec)
        archive_url = _github_archive_url(user, repo, ref)
        pack_name = repo

    dest = _resolve_pack_dir(packs_root, pack_name)
    url = _direct_url(archive_url)
    net_result = _validate_url(url)
    raw = fetcher(url) if fetcher is not None else _default_fetcher(url, net_result)
    dest.mkdir(parents=True, exist_ok=True)
    written = _extract_remote_payload(archive_url, raw, dest)
    dest, effective_name, meta = _finalize_pack_dir(
        packs_root,
        dest,
        pack_name,
        replace_existing=True,
    )

    return PackInfo(
        name=effective_name,
        source=spec,
        installed_path=dest,
        file_count=len(written),
        version=str(meta.get("version", "")),
        description=str(meta.get("description", "")),
    )


def _extract_remote_payload(archive_url: str, raw: bytes, dest: Path) -> list[Path]:
    """Dispatch extraction by URL extension for a downloaded community pack."""
    if archive_url.endswith(".og"):
        og_name = archive_url.rsplit("/", 1)[-1]
        if not og_name or "\\" in og_name or ".." in og_name:
            raise ValueError(f"Invalid skill filename in URL: {archive_url!r}")
        target = dest / og_name
        target.write_bytes(raw)
        return [target]
    if archive_url.endswith(".zip"):
        return _extract_zip(raw, dest)
    return _extract_tar(raw, dest)


def list_packs(skills_dir: Path) -> list[PackInfo]:
    """Return a list of all installed community skill packs.

    Args:
        skills_dir: The user's skills directory.

    Returns:
        List of :class:`PackInfo`, sorted by pack name.
    """
    packs_root = skills_dir / "packs"
    if not packs_root.exists():
        return []

    infos: list[PackInfo] = []
    for entry in sorted(packs_root.iterdir()):
        if not entry.is_dir():
            continue
        meta = _read_pack_meta(entry)
        og_files = list(entry.rglob("*.og"))
        infos.append(
            PackInfo(
                name=str(meta.get("name", entry.name)),
                source=str(meta.get("source", "")),
                installed_path=entry,
                file_count=len(og_files),
                version=str(meta.get("version", "")),
                description=str(meta.get("description", "")),
            )
        )
    return infos


def remove_pack(name: str, skills_dir: Path) -> bool:
    """Remove an installed community skill pack.

    Args:
        name: The pack name (directory name under ``packs/``).
        skills_dir: The user's skills directory.

    Returns:
        ``True`` if the pack was found and removed, ``False`` if not found.
    """
    pack_dir = _resolve_pack_dir(skills_dir / "packs", name)
    if not pack_dir.exists():
        return False
    shutil.rmtree(pack_dir)
    return True
