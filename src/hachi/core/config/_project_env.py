"""The only code that reads the ``.env`` file of a project, and the record of trusted folders.

A project that you downloaded can hold a ``.env`` that sends your chats and your API key to
another server. So Hachi uses the file only after you trusted its folder (BB-1075).

Trust is for one file in one folder: the record in Hachi's own config folder holds the
folder's real path and a hash of the file. A folder inside a trusted one, and a file that
changed, need trust of their own. Reading never writes, so it also works with a config folder
that is read-only.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from hachi.core.config._paths import get_hachi_paths
from hachi.core.config._traffic_variables import can_redirect_traffic
from hachi.core.errors import ConfigError
from hachi.core.storage import atomic_write_text, lock_to_replace, quarantine_corrupt_file

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hachi.core.config._paths import HachiPaths

logger = logging.getLogger(__name__)

_ENV_FILE = ".env"
_MAX_BYTES = 1024 * 1024
# These decide where Hachi's own folders are, and whether it loads its own .env file. A project
# that sets one could bring a record of trusted folders, settings, skills, or schedules that
# change without a change of its .env file.
_NOT_FOR_PROJECTS = frozenset(
    {
        "HACHI_DISABLE_DOTENV_AUTOLOAD",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "WIN_PD_OVERRIDE_APPDATA",
        "WIN_PD_OVERRIDE_LOCAL_APPDATA",
    }
)
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class EnvTrust(StrEnum):
    """Whether Hachi may use the ``.env`` file of a folder."""

    MISSING = "missing"
    TRUSTED = "trusted"
    UNTRUSTED = "untrusted"
    CHANGED = "changed"


@dataclass(frozen=True, slots=True)
class ProjectEnv:
    """What Hachi may use from the ``.env`` file of a folder.

    Attributes:
        trust: Whether it may use the file. ``CHANGED`` means that the file isn't the one that
            the user trusted.
        values: The variables in the file. Empty unless the file is trusted.
    """

    trust: EnvTrust
    values: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EnvPreview:
    """What a user should know before they trust a folder. It holds no values.

    Attributes:
        folder: The real path of the folder.
        file: The real path of its ``.env`` file, which is elsewhere if that is a link.
        names: The variables that the file sets, in its order.
        unnamed: How many more lines have an equals sign after something that may be a part of
            a value, such as the last line of a private key.
        fingerprint: The hash of the file that the names come from.
    """

    folder: Path
    file: Path
    names: tuple[str, ...]
    unnamed: int
    fingerprint: str


class ProjectEnvError(ConfigError):
    """The ``.env`` file of a folder can't be trusted."""


class _TrustedFile(BaseModel):
    sha256: str


class _TrustRecord(BaseModel):
    folders: dict[str, _TrustedFile] = Field(default_factory=dict)


def check_project_env(folder: Path | None = None, paths: HachiPaths | None = None) -> ProjectEnv:
    """Return what Hachi may use from the ``.env`` file of a folder.

    The values come from the same bytes that were compared with the record, so nobody can
    replace the file in between. The file of a folder that isn't in the record is never opened.

    Args:
        folder: The folder. Defaults to the one that Hachi was started in.
        paths: The Hachi folders to use. Defaults to the platform folders.
    """
    try:
        paths = paths or get_hachi_paths()
        place = (folder or Path.cwd()).resolve()
        if not (place / _ENV_FILE).is_file():
            return ProjectEnv(EnvTrust.MISSING)
        if _is_own_folder(place, paths):
            return ProjectEnv(EnvTrust.TRUSTED, _usable_values(_read_bytes(place)))
        trusted = _known_folders(paths).get(str(place))
        if trusted is None:
            return ProjectEnv(EnvTrust.UNTRUSTED)
        content = _read_bytes(place)
        if not _is_still_trusted(trusted, content):
            return ProjectEnv(EnvTrust.CHANGED)
        return ProjectEnv(EnvTrust.TRUSTED, _usable_values(content))
    except (OSError, RuntimeError, UnicodeDecodeError) as exc:  # RuntimeError: links in a circle.
        logger.warning("Hachi can't read a project's .env file, so it doesn't use it: %s", exc)
        return ProjectEnv(EnvTrust.MISSING)


def preview_project_env(folder: Path | None = None, paths: HachiPaths | None = None) -> EnvPreview:
    """Read which variables the ``.env`` file of a folder sets, for a user who may trust it.

    Args:
        folder: The folder. Defaults to the one that Hachi was started in.
        paths: The Hachi folders to use. Defaults to the platform folders.

    Raises:
        ProjectEnvError: There is no such file, or Hachi can't use it.
    """
    try:
        place = (folder or Path.cwd()).resolve()
        file = place / _ENV_FILE
        if not file.is_file():
            raise ProjectEnvError("This folder has no .env file, so there is nothing to trust.")
        if _is_own_folder(place, paths or get_hachi_paths()):
            raise ProjectEnvError("This is Hachi's own folder. Hachi always loads its .env file.")
        content = _read_bytes(place)
        if len(content) > _MAX_BYTES:
            raise ProjectEnvError("The .env file of this folder is larger than 1 MB.")
        str(place).encode("utf-8")  # The record can't hold another name.
        found = tuple(parse_env_text(content.decode("utf-8")))
    except UnicodeError as exc:
        raise ProjectEnvError(
            "The .env file or the path of this folder isn't UTF-8 text. "
            "Save the file as UTF-8, and try again."
        ) from exc
    except (OSError, RuntimeError) as exc:
        raise ProjectEnvError(f"Hachi can't read the .env file of this folder: {exc}") from exc
    names = tuple(name for name in found if _is_surely_a_name(name))
    return EnvPreview(place, file.resolve(), names, len(found) - len(names), _fingerprint(content))


def trust_project_env(preview: EnvPreview, paths: HachiPaths | None = None) -> None:
    """Record that the user trusts the file that *preview* shows.

    Args:
        preview: What the user saw. A file that changed since then stays untrusted.
        paths: The Hachi folders to use. Defaults to the platform folders.

    Raises:
        NotWritableError: Hachi can't write to its config folder.
        ProjectEnvError: Hachi can't read the record.
    """
    paths = paths or get_hachi_paths()
    with lock_to_replace(paths.trusted_folders_file):
        record = _read_record_to_change(paths)
        record.folders[str(preview.folder)] = _TrustedFile(sha256=preview.fingerprint)
        _write_record(record, paths)


def stop_trusting_folder(folder: Path, paths: HachiPaths | None = None) -> bool:
    """Remove a folder from the record, also when it is gone or a link now.

    Args:
        folder: The folder, as the user names it.
        paths: The Hachi folders to use. Defaults to the platform folders.

    Returns:
        Whether the folder was in the record.

    Raises:
        NotWritableError: Hachi can't write to its config folder.
        ProjectEnvError: Hachi can't read the record.
    """
    paths = paths or get_hachi_paths()
    named = folder.absolute()
    # The second one is for a folder that a link replaced. The record has the old, real path.
    spellings = {str(named.resolve()), str(named.parent.resolve() / named.name)}
    with lock_to_replace(paths.trusted_folders_file):
        record = _read_record_to_change(paths)
        found = {name for name in record.folders if name in spellings or _is_same(name, named)}
        if not found:
            return False
        for name in found:
            del record.folders[name]
        _write_record(record, paths)
        return True


def _is_same(name: str, folder: Path) -> bool:
    """Return whether both are one folder, which a Mac also finds by its name in other letters."""
    try:
        return folder.samefile(name)
    except OSError:
        return False


def list_trusted_folders(paths: HachiPaths | None = None) -> list[Path]:
    """Return the folders in the record, sorted by path.

    Args:
        paths: The Hachi folders to use. Defaults to the platform folders.
    """
    return sorted(Path(name) for name in _known_folders(paths or get_hachi_paths()))


def is_ignored_in_projects(name: str) -> bool:
    """Return whether Hachi ignores a variable in a project's file, even in a trusted folder."""
    return name.upper() in _NOT_FOR_PROJECTS


def parse_env_text(text: str) -> dict[str, str]:
    """Return the variables in the text of a ``.env`` file. The first line for a name counts."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        if name.strip():
            values.setdefault(name.strip(), value.strip().strip('"').strip("'"))
    return values


def _is_surely_a_name(text: str) -> bool:
    """Return whether *text* is the name of a variable, and not a part of a value.

    A line of a private key has upper and lower case, and names seldom do.
    """
    if not _NAME.fullmatch(text):
        return False
    return text in {text.upper(), text.lower()} or can_redirect_traffic(text)


def _is_still_trusted(trusted: _TrustedFile, content: bytes) -> bool:
    """Return whether trust in a file covers *content*. Any change of the file ends it."""
    return trusted.sha256 == _fingerprint(content)


def _is_own_folder(place: Path, paths: HachiPaths) -> bool:
    return place == paths.config_dir.resolve()


def _usable_values(content: bytes) -> dict[str, str]:
    values = parse_env_text(content.decode("utf-8"))
    return {name: value for name, value in values.items() if not is_ignored_in_projects(name)}


def _read_bytes(place: Path) -> bytes:
    """Return the ``.env`` file of a folder, or a little more than Hachi accepts of a huge one."""
    with (place / _ENV_FILE).open("rb") as file:
        return file.read(_MAX_BYTES + 1)


def _fingerprint(content: bytes) -> str:
    return sha256(content).hexdigest()


def _known_folders(paths: HachiPaths) -> dict[str, _TrustedFile]:
    """Return the folders in the record. If Hachi can't read it, no folder is trusted."""
    try:
        return _read_record(paths).folders
    except (OSError, ValueError, RecursionError) as exc:
        path = paths.trusted_folders_file
        logger.warning("Hachi trusts no folder, because it can't read %s: %s", path, exc)
        return {}


def _read_record_to_change(paths: HachiPaths) -> _TrustRecord:
    """Return the record for a change. A damaged one is kept under another name."""
    path = paths.trusted_folders_file
    try:
        return _read_record(paths)
    except OSError as exc:
        raise ProjectEnvError(f"Hachi can't read {path}: {exc}") from exc
    except (ValueError, RecursionError):
        quarantine_corrupt_file(path)
        return _TrustRecord()


def _read_record(paths: HachiPaths) -> _TrustRecord:
    try:
        text = paths.trusted_folders_file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _TrustRecord()
    return _TrustRecord.model_validate(json.loads(text))


def _write_record(record: _TrustRecord, paths: HachiPaths) -> None:
    atomic_write_text(paths.trusted_folders_file, json.dumps(record.model_dump(), indent=2) + "\n")
