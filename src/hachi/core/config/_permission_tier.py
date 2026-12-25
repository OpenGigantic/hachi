"""Save the permission tier, and work out which one is in force.

The tier is in the permissions file, next to the rules it governs, and in settings.toml,
where people look for a setting. Hachi writes both. When a hand edit makes them disagree,
nobody can tell which one the user meant, so the strictest applies and Hachi says so
(BB-369). A missing permissions file names no tier, so settings.toml decides alone, and the
next session writes the file again.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, get_args

from pydantic import ValidationError

from hachi.core.config._first_start import _read_table
from hachi.core.config._loader import read_env
from hachi.core.config._paths import get_hachi_paths
from hachi.core.config._saved_settings import write_tier_setting
from hachi.core.config._settings import PermissionsSettings, PermissionTier
from hachi.core.config._settings_problems import SettingsFileError
from hachi.core.security import (
    AskBeforePolicy,
    PermissionGate,
    generate_permissions_og,
    lock_permissions,
    read_permissions_tier,
    require_one_item,
    set_permissions_tier,
    write_permissions,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from hachi.core.config._paths import HachiPaths
    from hachi.core.security import TierChange

_SETTINGS = "settings.toml"
_TIER_VARIABLE = "HACHI_PERMISSION_TIER"
_UNREADABLE = "can't be read"
_MISSING = "is missing"


@dataclass(frozen=True)
class PermissionsInForce:
    """The permission rules that a new session gets.

    Attributes:
        gate: The gate that enforces them.
        notice: What to tell the user when the places that name a tier disagree, or None.
        is_unset: Whether there is no permissions file, and the settings name no tier either.
    """

    gate: PermissionGate
    notice: str | None = None
    is_unset: bool = False

    @property
    def tier(self) -> str:
        """The tier in force."""
        return self.gate.tier


@dataclass(frozen=True)
class _Source:
    """A place that names a tier, or the reason it can't."""

    place: str
    tier: str = ""
    problem: str = ""

    @property
    def speaks(self) -> bool:
        return bool(self.tier or self.problem)

    def __str__(self) -> str:
        return f"{self.place} {self.problem}" if self.problem else f"{self.place} says {self.tier}"


def permissions_in_force(
    permissions_file: Path | None = None, paths: HachiPaths | None = None
) -> PermissionsInForce:
    """Return the rules a new session gets, from the settings and the permissions file.

    Args:
        permissions_file: The permissions file, if it isn't the one in *paths*.
        paths: The Hachi folders to use. Defaults to the platform folders.
    """
    paths = paths or get_hachi_paths()
    path = permissions_file or paths.permissions_file
    settings = _read_settings_source(paths)
    environment = _Source(_TIER_VARIABLE, read_env(_TIER_VARIABLE, "").strip())
    file = _read_file_source(path)

    limits = [source.tier for source in (settings, environment) if source.speaks]
    is_missing = file.problem == _MISSING
    if file.problem and not (is_missing and settings.tier):
        limits.append("")  # An unreadable file, or no file and no setting, means sandbox.
    gate = PermissionGate(path, at_most=limits, asks=_read_switches(paths))
    sources = [source for source in (settings, environment, file) if source.speaks]
    if all(source.tier == gate.tier for source in sources if source.problem != _MISSING):
        return PermissionsInForce(gate, is_unset=is_missing and not settings.speaks)
    notice = f"{_describe(sources, gate.tier)} {_advise(sources, gate.tier)}"
    return PermissionsInForce(gate, notice, is_missing and not settings.speaks)


def write_missing_permissions(
    permissions_file: Path | None = None, paths: HachiPaths | None = None
) -> None:
    """Write the permissions file if there is none, for the tier that settings.toml names.

    On a home where setup never ran and the settings name no tier, that is the default tier.
    Call this before anything else writes settings.toml.

    Args:
        permissions_file: The permissions file, if it isn't the one in *paths*.
        paths: The Hachi folders to use. Defaults to the platform folders.
    """
    paths = paths or get_hachi_paths()
    path = permissions_file or paths.permissions_file
    if path.exists():
        return
    settings = _read_settings_source(paths)
    is_new_home = not settings.speaks and not paths.onboarding_state_file.exists()
    tier = PermissionsSettings().tier if is_new_home else settings.tier
    if tier not in get_args(PermissionTier):
        return
    with lock_permissions(path):
        if not path.exists():  # Another program may have been first.
            write_permissions(path, generate_permissions_og(tier))


def read_folder_answer(answer: object) -> list[str] | None:
    """Return the allowed folders that a setup plan names, or None if it names none.

    Raises:
        GrantError: If the permissions file can't hold one of them.
    """
    if not isinstance(answer, list):
        return None
    folders = [str(folder) for folder in answer if str(folder).strip()]
    for folder in folders:
        require_one_item(folder)
    return folders or None


def save_permission_tier(
    tier: str,
    folders: Sequence[str] | None = None,
    *,
    permissions_file: Path | None = None,
    paths: HachiPaths | None = None,
    from_scratch: bool = False,
) -> TierChange:
    """Save the tier the user chose in the permissions file and in settings.toml.

    Args:
        tier: ``sandbox``, ``guided``, or ``unrestricted``.
        folders: The allowed folders, if the user chose them too.
        permissions_file: The permissions file, if it isn't the one in *paths*.
        paths: The Hachi folders to use. Defaults to the platform folders.
        from_scratch: Whether to drop the user's earlier rules.

    Returns:
        Which of the user's earlier rules were kept.

    Raises:
        SettingsFileError: If settings.toml can't be read. Nothing is saved then.
        GrantError: If the permissions file can't be changed. Nothing is saved then.
    """
    paths = paths or get_hachi_paths()
    path = permissions_file or paths.permissions_file
    # Both files change under the lock, so that two choices at once can't leave them different.
    with lock_permissions(path):
        _read_table(paths.global_config_toml)
        change = set_permissions_tier(path, tier, folders, from_scratch=from_scratch)
        write_tier_setting(tier, paths)
    return change


def _read_switches(paths: HachiPaths) -> AskBeforePolicy:
    """Return the saved switches, which are on unless the settings clearly turn them off."""
    try:
        permissions = _read_table(paths.global_config_toml).get("permissions", {})
        saved = PermissionsSettings.model_validate(permissions).ask_before
    except (SettingsFileError, ValidationError):
        return AskBeforePolicy()
    return AskBeforePolicy(saved.spend_over_threshold, saved.network_egress, saved.delete_files)


def _read_settings_source(paths: HachiPaths) -> _Source:
    try:
        permissions = _read_table(paths.global_config_toml).get("permissions", {})
    except SettingsFileError:
        return _Source(_SETTINGS, problem=_UNREADABLE)
    named = permissions.get("tier", "") if isinstance(permissions, dict) else ""
    return _Source(_SETTINGS, str(named).strip())


def _read_file_source(path: Path) -> _Source:
    if not path.exists():
        return _Source(path.name, problem=_MISSING)
    tier = read_permissions_tier(path)
    return _Source(path.name, tier) if tier else _Source(path.name, problem=_UNREADABLE)


def _describe(sources: list[_Source], tier: str) -> str:
    said = " and ".join(str(source) for source in sources)
    return f"{said}. Hachi uses the strictest, {tier}."


def _advise(sources: list[_Source], tier: str) -> str:
    if any(source.place == _SETTINGS and source.problem for source in sources):
        return f"Fix {_SETTINGS} to use the saved tier."
    saved = {source.tier for source in sources if source.place != _TIER_VARIABLE}
    if saved == {tier}:
        return f"{_TIER_VARIABLE} can make the tier stricter, not looser."
    if tier not in saved and any(source.place == _TIER_VARIABLE for source in sources):
        return f"Unset {_TIER_VARIABLE} to use the saved tier."
    return "To settle it, choose a tier in the settings or with `hachi permissions --tier <tier>`."
