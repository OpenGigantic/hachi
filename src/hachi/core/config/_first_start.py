"""What a start may do to the user's settings before setup has run.

A start sets Hachi up by itself only while nobody has chosen a provider. These
functions find out whether somebody has, and stop at a file that can't be used.
"""

from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, Any

from hachi.core.config._loader import _deep_merge, load_effective_config
from hachi.core.config._paths import get_hachi_paths
from hachi.core.config._settings import ProviderSettings, default_config
from hachi.core.config._settings_problems import SettingsFileError, load_settings
from hachi.core.security import generate_permissions_og, lock_permissions, write_permissions

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from pathlib import Path

    from hachi.core.config._paths import HachiPaths
    from hachi.core.config._settings import PermissionTier, ResolvedConfig

# A start records "lightning" when it sets Hachi up by itself. The guided setup records
# another tier, so the same provider table is a choice when it comes from there. Its steps
# stay recorded when a later setup keeps the provider and names the tier "lightning".
_AUTOMATIC_SETUP_TIERS = (None, "lightning")
_GUIDED_STEP = "memory"

_NEXT_STEP = (
    "Hachi calls no model until this is fixed. Check your settings with hachi config-validate."
)

# Models that earlier versions wrote when nobody had chosen one (BB-478).
_EARLIER_DEFAULT_MODELS = ("claude-haiku-4-5",)


def load_saved_settings(
    paths: HachiPaths | None = None, overrides: Mapping[str, Any] | None = None
) -> ResolvedConfig:
    """Read the user's settings file by itself, without environment variables.

    Args:
        paths: The Hachi folders to use. Defaults to the platform folders.
        overrides: Values that go before the ones in the file.

    Returns:
        The saved settings, with the default for everything the file leaves out.

    Raises:
        SettingsFileError: If the file can't be parsed or holds an invalid value.
    """
    settings_file = (paths or get_hachi_paths()).global_config_toml
    return _build_settings(settings_file, _read_table(settings_file), overrides or {})


def check_settings_text(text: str) -> None:
    """Check that Hachi can use a text as the user's settings file.

    Raises:
        SettingsFileError: If the text can't be parsed or holds an invalid value.
    """
    settings_file = get_hachi_paths().global_config_toml
    try:
        saved = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise SettingsFileError(f"{settings_file}: {exc}") from exc
    _build_settings(settings_file, saved, {})


def _build_settings(
    settings_file: Path, saved: dict[str, Any], overrides: Mapping[str, Any]
) -> ResolvedConfig:
    defaults = default_config().model_dump(include={"capabilities"})
    merged = _deep_merge(_deep_merge(defaults, saved), dict(overrides))
    return load_settings(merged, {str(settings_file): saved, "The command's options": overrides})


def load_usable_config(paths: HachiPaths | None = None) -> ResolvedConfig:
    """Return the effective settings for something that calls a model or spends money.

    ``load_effective_config`` goes on with the defaults when the file can't be parsed. They
    name another provider and no spending caps, so a chat must not start on them (BB-605).

    Args:
        paths: The Hachi folders to use. Defaults to the platform folders.

    Raises:
        SettingsFileError: If the file can't be parsed, or if a source holds a value that
            Hachi can't use. The message says what to do next.
    """
    paths = paths or get_hachi_paths()
    try:
        _read_table(paths.global_config_toml)
        return load_effective_config(paths=paths)
    except SettingsFileError as exc:
        raise SettingsFileError(f"{exc.detail}\n{_NEXT_STEP}", exc.problems) from exc


def has_chosen_provider(
    paths: HachiPaths,
    project_dir: Path | None = None,
    *,
    setup_tier: str | None = None,
    steps: Collection[str] = (),
) -> bool:
    """Whether a settings file holds a provider that automatic setup must not replace.

    The provider that Hachi writes when it finds none isn't a choice, so a key that
    appears later can still replace it. A file that can't be parsed counts as a choice,
    because nobody can tell what it says (BB-1347).

    Args:
        paths: The Hachi folders to use.
        project_dir: A project whose own settings file counts too.
        setup_tier: The setup tier recorded for this home, or None if setup never ran.
        steps: The setup steps recorded for this home.
    """
    try:
        saved = _read_table(paths.global_config_toml).get("provider")
        local = (
            _read_table(project_dir / ".hachi" / "settings.toml").get("provider")
            if project_dir
            else None
        )
    except SettingsFileError:
        return True
    was_automatic = setup_tier in _AUTOMATIC_SETUP_TIERS and _GUIDED_STEP not in steps
    if saved and was_automatic and _is_written_by_default(saved):
        return bool(local)
    return bool(saved or local)


def write_first_permissions(paths: HachiPaths, tier: PermissionTier) -> None:
    """Write the device permissions for *tier* on a home where setup never ran.

    Without that file the agent runs in the sandbox tier, whatever the settings say.
    """
    if paths.permissions_file.exists() or paths.onboarding_state_file.exists():
        return
    with lock_permissions(paths.permissions_file):
        if not paths.permissions_file.exists():  # Another program may have been first.
            write_permissions(paths.permissions_file, generate_permissions_og(tier))


def _is_written_by_default(provider: object) -> bool:
    """Whether *provider* is the complete table Hachi writes without a user's answer.

    A table written by hand differs, because it has no empty ``allowed_models`` and
    ``headers``. One from an earlier version lacks only the settings that came later.
    """
    if not isinstance(provider, dict) or not {"allowed_models", "headers"} <= provider.keys():
        return False
    default = ProviderSettings().model_dump(exclude_none=True)
    complete = {**default, **provider}
    if complete["model"] in _EARLIER_DEFAULT_MODELS:
        complete["model"] = default["model"]
    return complete in (default, {**default, "api_key_env": "ANTHROPIC_API_KEY"})


def _read_table(path: Path) -> dict[str, Any]:
    """Parse a settings file, where a missing one is empty."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise SettingsFileError(f"{path}: {exc}") from exc
