"""Tell which folders and commands Hachi may use without asking, and change them.

The permissions file keeps each list on one line, separated by commas. An item that the file
would read as something else is refused, because it would allow what nobody chose (BB-632).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from hachi.core.errors import HachiError
from hachi.core.security._permissions import _get_config, _resolve_path
from hachi.core.security._permissions_file import save_user_rule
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
# A change reads the file and writes it back, so two at once could lose one.
_changing = threading.Lock()


class GrantError(HachiError, ValueError):
    """A folder or command can't be allowed or removed, and nothing was changed."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="security.grant", http_status=400)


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


def require_one_item(item: str) -> None:
    """Check that the permissions file would read *item* as one item.

    Raises:
        GrantError: If it wouldn't.
    """
    if "," in item or len(item.splitlines()) != 1:
        raise GrantError(
            f"Hachi can't save {item!r}: the permissions file separates its entries with "
            "commas, so each part would count by itself."
        )


def grant(path: Path, kind: GrantKind, item: str) -> bool:
    """Allow a folder or a command in the permissions file at *path*.

    Returns:
        Whether the file changed. It doesn't when the item is already allowed.

    Raises:
        GrantError: If the file can't hold the item, or can't be read.
    """
    if item == _EVERYTHING:
        raise GrantError(f"Choose the Open safety level to allow every {kind}.")
    require_one_item(item)
    wanted = str(_resolve_path(item)) if kind == "folder" else item
    with _changing:
        allowed = _read_items(path, kind)
        if allowed is None or _identify(kind, wanted) in {_identify(kind, a) for a in allowed}:
            return False
        _save_items(path, kind, [*allowed, wanted])
    return True


def revoke(path: Path, kind: GrantKind, item: str) -> bool:
    """Remove a folder or a command from the permissions file at *path*.

    An item with a comma stands for its parts, because the file allows each one.

    Returns:
        Whether the file changed. It doesn't when everything is allowed.

    Raises:
        GrantError: If the file can't be read.
    """
    unwanted = {_identify(kind, part) for part in split_items(item)}
    with _changing:
        allowed = _read_items(path, kind) or []
        left = [one for one in allowed if _identify(kind, one) not in unwanted]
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
