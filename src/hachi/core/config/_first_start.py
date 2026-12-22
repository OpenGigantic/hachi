"""What a start may do to the user's settings before setup has run.

A start sets Hachi up by itself only while nobody has chosen a provider. These
functions find out whether somebody has, and stop at a file that can't be used.
"""

from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from hachi.core.config._settings import ProviderSettings, ResolvedConfig
from hachi.core.errors import ConfigError
from hachi.core.security import generate_permissions_og

if TYPE_CHECKING:
    from pathlib import Path

    from hachi.core.config._paths import HachiPaths
    from hachi.core.config._settings import PermissionTier

# A start records "lightning" when it sets Hachi up by itself. The guided setup records
# another tier, so the same provider table is a choice when it comes from there.
_AUTOMATIC_SETUP_TIERS = (None, "lightning")


class SettingsFileError(ConfigError):
    """A settings file exists, but it can't be read or holds a value Hachi doesn't accept."""


def load_saved_settings(paths: HachiPaths) -> ResolvedConfig:
    """Read the user's settings file by itself, without environment variables.

    Args:
        paths: The Hachi folders to use.

    Returns:
        The saved settings, with the default for everything the file leaves out.

    Raises:
        SettingsFileError: If the file can't be parsed or holds an invalid value.
    """
    path = paths.global_config_toml
    saved = _read_table(path)
    try:
        return ResolvedConfig.model_validate(saved)
    except ValidationError as exc:
        # The rejected values stay out of the message, because a header can hold a token.
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors(include_input=False, include_url=False)
        )
        raise SettingsFileError(f"{path}: {problems}") from exc


def has_chosen_provider(
    paths: HachiPaths, project_dir: Path | None = None, *, setup_tier: str | None = None
) -> bool:
    """Whether a settings file holds a provider that automatic setup must not replace.

    The provider that Hachi writes when it finds none isn't a choice, so a key that
    appears later can still replace it. A file that can't be parsed counts as a choice,
    because nobody can tell what it says (BB-347).

    Args:
        paths: The Hachi folders to use.
        project_dir: A project whose own settings file counts too.
        setup_tier: The setup tier recorded for this home, or None if setup never ran.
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
    if saved and setup_tier in _AUTOMATIC_SETUP_TIERS and _is_written_by_default(saved):
        return bool(local)
    return bool(saved or local)


def write_first_permissions(paths: HachiPaths, tier: PermissionTier) -> None:
    """Write the device permissions for *tier* on a home where setup never ran.

    Without that file the agent runs in the sandbox tier, whatever the settings say.
    """
    if paths.permissions_file.exists() or paths.onboarding_state_file.exists():
        return
    paths.permissions_file.parent.mkdir(parents=True, exist_ok=True)
    paths.permissions_file.write_text(generate_permissions_og(tier), encoding="utf-8")


def _is_written_by_default(provider: object) -> bool:
    """Whether *provider* is the complete table Hachi writes without a user's answer.

    A table written by hand differs, because it has no empty ``allowed_models`` and
    ``headers``.
    """
    default = ProviderSettings().model_dump(exclude_none=True)
    return provider in (default, {**default, "api_key_env": "ANTHROPIC_API_KEY"})


def _read_table(path: Path) -> dict[str, Any]:
    """Parse a settings file, where a missing one is empty."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise SettingsFileError(f"{path}: {exc}") from exc
