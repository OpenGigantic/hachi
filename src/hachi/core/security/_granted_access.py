"""Tell which folders and commands Hachi may use without asking, and change them.

The permissions file keeps each list on one line, separated by commas. An item that the file
would read as something else is refused, because it would allow what nobody chose (BB-632).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from hachi.core.security._permissions import _get_config, _resolve_path
from hachi.core.security._permissions_file import (
    GrantError,
    lock_permissions,
    require_one_item,
    save_user_rule,
)
from hachi.core.security._tier_rules import read_rules, split_items

if TYPE_CHECKING:
    from pathlib import Path

    from hachi.core.security._permissions import PermissionGate

GrantKind = Literal["folder", "command"]

_RULES: dict[GrantKind, tuple[str, str]] = {
    "folder": ("filesystem", "allowed_paths"),
    "command": ("terminal", "allowed_commands"),
}
_EVERYTHING = "*"


@dataclass(frozen=True, slots=True)
class GrantedAccess:
    """What a gate lets Hachi use without asking.

    Attributes:
        folders: The allowed folders. Empty when *all_folders* is true.
        commands: The allowed commands. Empty when *all_commands* is true.
        all_folders: Whether every folder is allowed that isn't blocked.
        all_commands: Whether every command is allowed that isn't blocked.
        runs_commands: Whether Hachi may run commands at all.
    """

    folders: tuple[str, ...]
    commands: tuple[str, ...]
    all_folders: bool
    all_commands: bool
    runs_commands: bool


def describe_access(gate: PermissionGate) -> GrantedAccess:
    """Return what *gate* allows without asking."""
    files, terminal = gate._fs, gate._term
    return GrantedAccess(
        folders=tuple(str(folder) for folder in files.allowed_paths),
        commands=terminal.allowed_commands,
        all_folders=files.allow_all,
        all_commands=terminal.allow_all,
        runs_commands=terminal.enabled,
    )


def grant(path: Path, kind: GrantKind, item: str) -> bool:
    """Allow a folder or a command in the permissions file at *path*.

    Returns:
        Whether the file changed. It doesn't when the item is already allowed.

    Raises:
        GrantError: If the file can't hold the item, or can't be read or changed.
    """
    if item == _EVERYTHING:
        raise GrantError(f"Choose the Open safety level to allow every {kind}.")
    wanted = str(_resolve_path(item)) if kind == "folder" else item
    for name in (item, wanted):  # A link can lead to a folder with another kind of name.
        require_one_item(name)
    with lock_permissions(path):
        allowed = _read_items(path, kind)
        if allowed is None or _identify(kind, wanted) in {_identify(kind, a) for a in allowed}:
            return False
        _save_items(path, kind, [*allowed, wanted])
    return True


def revoke(path: Path, kind: GrantKind, item: str) -> bool:
    """Remove a folder or a command from the permissions file at *path*.

    An item with a comma stands for its parts, because the file allows each one.

    Returns:
        Whether the file changed. It doesn't when everything is allowed, or when the list
        doesn't have the item.

    Raises:
        GrantError: If the file can't be read or changed.
    """
    unwanted = split_items(item)
    with lock_permissions(path):
        allowed = _read_items(path, kind) or []
        left = [one for one in allowed if not any(_is_same(kind, one, part) for part in unwanted)]
        if len(left) == len(allowed):
            return False
        _save_items(path, kind, left)
    return True


def _read_items(path: Path, kind: GrantKind) -> list[str] | None:
    """Return the items that the file allows, with its tier's defaults, or None for all."""
    rules = read_rules(path)
    tier = rules["device_access"].config.get("tier") if "device_access" in rules else None
    if not tier:
        raise GrantError(f"Hachi can't read {path}, so nothing was changed.")
    section, key = _RULES[kind]
    value = _get_config(rules, section, tier).get(key, "").strip()
    return None if value == _EVERYTHING else split_items(value)


def _save_items(path: Path, kind: GrantKind, items: list[str]) -> None:
    if not save_user_rule(path, ".".join(_RULES[kind]), ", ".join(items)):
        raise GrantError(f"Hachi can't change {path} safely, so nothing was changed.")


def _identify(kind: GrantKind, item: str) -> str:
    """Return the same text for two ways to write one folder, such as ``~/work``."""
    return str(_resolve_path(item)) if kind == "folder" else item


def _is_same(kind: GrantKind, item: str, other: str) -> bool:
    """Return whether two items mean one folder or command.

    Only the disk knows whether ``Work`` and ``work`` are one folder. If one of the two doesn't
    exist, they are two.
    """
    names = _identify(kind, item), _identify(kind, other)
    if kind == "command" or names[0] == names[1]:
        return names[0] == names[1]
    try:
        return _resolve_path(item).samefile(_resolve_path(other))
    except OSError:
        return False
