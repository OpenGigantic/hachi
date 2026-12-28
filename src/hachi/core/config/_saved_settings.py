"""Change the user's settings file without losing what others save at the same time.

A change reads the file, edits what it read, and writes it back. All of that happens under
one lock, for other processes too (BB-602). It starts from the file alone, so a value that
the environment sets for one run is never saved (BB-603).

The lock isn't reentrant, so a block below must not call anything that saves a setting.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import tomlkit
from tomlkit.exceptions import TOMLKitError

from hachi.core.config._first_start import _read_table, load_saved_settings
from hachi.core.config._loader import detect_provider, write_global_config
from hachi.core.config._paths import get_hachi_paths
from hachi.core.config._settings import ProviderSettings
from hachi.core.config._settings_problems import SettingsFileError
from hachi.core.storage import NotWritableError, atomic_write_text, lock_to_replace

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from typing import Any

    from hachi.core.config._paths import HachiPaths
    from hachi.core.config._settings import ResolvedConfig


@contextmanager
def lock_settings(paths: HachiPaths | None = None) -> Iterator[None]:
    """Keep everyone else from saving settings until the block ends.

    Only a change needs this. To read the settings, nobody has to wait or to write anything,
    so Hachi also runs with a settings folder that it can't write to (BB-663). A change that
    also needs ``lock_permissions`` takes that one first.

    Args:
        paths: The Hachi folders to use. Defaults to the platform folders.

    Raises:
        SettingsFileError: If the file can't be changed. The block doesn't run then.
    """
    paths = paths or get_hachi_paths()
    try:
        with lock_to_replace(paths.global_config_toml):
            yield
    except NotWritableError as exc:
        raise SettingsFileError(exc.detail) from exc


@contextmanager
def edit_saved_settings(
    paths: HachiPaths | None = None, *, replacing: Mapping[str, Any] | None = None
) -> Iterator[ResolvedConfig]:
    """Let the block change the saved settings, and save them when it ends.

    Nothing is saved when the block raises an exception.

    Args:
        paths: The Hachi folders to use. Defaults to the platform folders.
        replacing: Values to use if the file holds one that Hachi can't use, so that a
            command can repair the value it sets.

    Yields:
        The settings in the file, without what the environment adds.

    Raises:
        SettingsFileError: If the file can't be parsed or holds an invalid value.
    """
    paths = paths or get_hachi_paths()
    with lock_settings(paths):
        try:
            config = load_saved_settings(paths)
        except SettingsFileError:
            if not replacing:
                raise
            config = load_saved_settings(paths, replacing)
        yield config
        write_global_config(config, paths)


@contextmanager
def edit_settings_document(paths: HachiPaths | None = None) -> Iterator[tomlkit.TOMLDocument]:
    """Let the block change the settings file itself, for a table without a settings model.

    Nothing is saved when the block raises an exception or changes nothing.

    Args:
        paths: The Hachi folders to use. Defaults to the platform folders.

    Yields:
        The contents of the file, with its comments.

    Raises:
        SettingsFileError: If the file can't be parsed.
    """
    paths = paths or get_hachi_paths()
    target = paths.global_config_toml
    with lock_settings(paths):
        _read_table(target)
        text = target.read_text(encoding="utf-8") if target.exists() else ""
        try:
            doc = tomlkit.parse(text)
        except TOMLKitError as exc:
            raise SettingsFileError(f"{target}: {exc}") from exc
        yield doc
        changed = tomlkit.dumps(doc)
        if changed != text:
            atomic_write_text(target, changed)


def use_provider_in_force(config: ResolvedConfig) -> None:
    """Fill in the provider that chats use now, if the file doesn't name its kind.

    Call this before you change one field of the provider. Without it, a model for the
    provider in the environment would be saved without that provider.

    Args:
        config: The saved settings that you are changing.
    """
    if "kind" in config.provider.model_fields_set:
        return
    saved = config.provider.model_dump(exclude_unset=True)
    in_force = {"kind": config.provider.kind, **saved, **detect_provider()}
    config.provider = ProviderSettings.model_validate(in_force)


def write_tier_setting(tier: str, paths: HachiPaths) -> None:
    """Write only the permission tier to the user's global settings file.

    Args:
        tier: The tier the user chose.
        paths: The Hachi folders to use.
    """
    with edit_settings_document(paths) as doc:
        doc.setdefault("permissions", tomlkit.table())["tier"] = tier


def remove_mcp_server_setting(name: str, paths: HachiPaths, *, with_switch: bool = False) -> bool:
    """Remove an MCP server from the user's global settings file.

    Args:
        name: The server's name.
        paths: The Hachi folders to use.
        with_switch: Whether to remove a table that only turns the server off, too. Without
            it, such a table stays, because it keeps a bundled server off.

    Returns:
        Whether a table was removed.
    """
    with edit_settings_document(paths) as doc:
        servers = doc.get("mcp_servers", {})
        entry = servers.get(name, {})
        if not (entry.get("command") or entry.get("url") or (entry and with_switch)):
            return False
        del servers[name]
        return True
