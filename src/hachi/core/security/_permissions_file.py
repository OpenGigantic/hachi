"""Change one thing in the user's permissions file, and nothing else that they wrote.

The file keeps each list on one line, separated by commas.
"""

from __future__ import annotations

import logging
import re
import shutil
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.errors import HachiError
from hachi.core.security._permissions import _TIER_DEFAULTS, generate_permissions_og
from hachi.core.security._tier_rules import (
    TIER_SECTION,
    PermissionNode,
    add_items,
    parse_rules,
    read_back,
    read_rules,
    rules_for_tier,
    set_by_user,
    split_items,
    tier_of,
    user_rules,
)
from hachi.core.storage import NotWritableError, atomic_write_text, lock_to_replace

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

    from hachi.core.security._tier_rules import Rules

logger = logging.getLogger(__name__)

_NODE = re.compile(r"::node\[(.+?)\]")
_BLOCK = re.compile(r"::(?!end\b)\w")
_BLOCKED_FOLDERS = re.compile(r"(?m)^\s*blocked_paths\s*[=:](.*)$")
_ALLOWED_FOLDERS = "filesystem.allowed_paths"

_RULE_NAMES = {
    _ALLOWED_FOLDERS: "allowed folders",
    "filesystem.blocked_paths": "blocked folders",
    "filesystem.allow_write": "write access",
    "filesystem.allow_delete": "delete access",
    "filesystem.max_file_size_mb": "file size limit",
    "terminal.enabled": "terminal access",
    "terminal.allowed_commands": "allowed commands",
    "terminal.blocked_commands": "blocked commands",
    "terminal.timeout": "command time limit",
    "mcp_filesystem.enabled": "MCP filesystem server",
}


@dataclass(frozen=True)
class TierChange:
    """What changing the tier did with the rules that were already there.

    Attributes:
        kept: The rules the user set earlier that still apply, in words.
        backup: The copy of a file that couldn't be read and was replaced, if any.
    """

    kept: tuple[str, ...] = ()
    backup: Path | None = None


class GrantError(HachiError, ValueError):
    """A change of the permissions file was refused, and nothing was changed."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="security.grant", http_status=400)


@contextmanager
def lock_permissions(path: Path) -> Iterator[None]:
    """Keep everyone else from changing the permissions file at *path* until the block ends.

    A change reads the file and writes it back, and both belong in one block. Otherwise a
    change that another program makes in between is lost, such as a blocked folder (BB-664).
    To read the file, nobody needs this.

    A new tier changes settings.toml too. Take this lock first, and ``lock_settings`` inside
    it. In the other order, two changes could wait for each other forever. The lock isn't
    reentrant, so the block must not call anything else that takes it.

    Raises:
        GrantError: If the file can't be changed. The block doesn't run then.
    """
    try:
        with lock_to_replace(path):
            yield
    except NotWritableError as exc:
        raise GrantError(exc.detail) from exc


def write_permissions(path: Path, text: str) -> None:
    """Replace the whole permissions file at *path* with *text*, inside ``lock_permissions``.

    The file keeps its mode, and a new one is only for its owner. If *path* is a link, it
    stays one, and the file that it names changes.

    Raises:
        GrantError: If the file can't be replaced. It stays as it was then.
    """
    file = path.resolve()
    try:
        mode = stat.S_IMODE(file.stat().st_mode) if file.exists() else 0o600
        atomic_write_text(file, text, mode=mode)
    except OSError as exc:
        raise GrantError(NotWritableError(file, exc.strerror or str(exc)).detail) from exc


def require_one_item(item: str) -> None:
    """Check that the permissions file gives *item* back exactly as it is.

    A rule for ``/data/trail `` would count for ``/data/trail``, so it would open or block a
    folder that nobody chose (BB-632, BB-662).

    Raises:
        GrantError: If it doesn't.
    """
    found = read_back(item)
    if found != [item]:
        read_as = " and ".join(repr(each) for each in found) or "nothing"
        raise GrantError(
            f"Hachi can't save {item!r}, because the permissions file would read it as "
            f"{read_as}. Use a name without commas, line breaks, and spaces at its ends."
        )


def read_permissions_tier(path: Path) -> str | None:
    """Return the tier that the permissions file names, or None if it names none."""
    rules = read_rules(path)
    if "tier" not in rules.get(TIER_SECTION, PermissionNode()).config:
        return None
    return rules[TIER_SECTION].config["tier"]


def set_permissions_tier(
    path: Path,
    tier: str,
    folders: Sequence[str] | None = None,
    *,
    from_scratch: bool = False,
) -> TierChange:
    """Put *tier* into the permissions file at *path*, and keep the user's own rules.

    Comments, extra sections, and every value the user changed stay as they are. A folder
    that was blocked is still blocked afterward. A file that can't be read is kept as a copy.
    Call this inside ``lock_permissions``.

    Args:
        path: The permissions file. It is created if it doesn't exist.
        tier: ``sandbox``, ``guided``, or ``unrestricted``.
        folders: The allowed folders, if the user chose them too.
        from_scratch: Whether to drop the user's rules and comments instead.

    Returns:
        What was kept, so that the caller can say so.

    Raises:
        GrantError: If the file can't hold one of the folders.
    """
    chosen = list(folders) if folders else None
    for folder in chosen or ():
        require_one_item(folder)
    if from_scratch or not path.exists():
        write_permissions(path, generate_permissions_og(tier, chosen))
        return TierChange()
    saved = read_rules(path)
    if "tier" in saved.get(TIER_SECTION, PermissionNode()).config:
        rules = rules_for_tier(saved, tier, _TIER_DEFAULTS)
        if chosen:
            rules = set_by_user(rules, _ALLOWED_FOLDERS, ", ".join(chosen))
        text = _with_rules(path.read_text(encoding="utf-8"), saved, rules)
        if _says(parse_rules(text), rules):
            write_permissions(path, text)
            return TierChange(kept=_describe(rules))
    return _replace_unreadable(path, tier, chosen)


def save_user_rule(path: Path, name: str, value: str) -> bool:
    """Set one rule in the permissions file at *path* to a value that the user chose.

    Call this inside ``lock_permissions``.

    Args:
        path: The permissions file.
        name: The rule, such as ``filesystem.allowed_paths``.
        value: Its new value.

    Returns:
        Whether the file holds the rule now. If its layout doesn't allow that, the file is
        left as it was.
    """
    saved = read_rules(path)
    rules = set_by_user(saved, name, value)
    text = _with_rules(path.read_text(encoding="utf-8"), saved, rules)
    if not _says(parse_rules(text), rules):
        return False
    write_permissions(path, text)
    return True


def add_folder(path: Path, key: str, folder: str) -> list[str]:
    """Add a folder to a list of the permissions file at *path*, unless it is there already.

    Call this inside ``lock_permissions``, with a folder that ``require_one_item`` accepts.

    Args:
        path: The permissions file.
        key: The list, which is ``allowed_paths`` or ``blocked_paths``.
        folder: The full path of the folder.

    Returns:
        What the list had before. The file doesn't change if that is ``*`` or has the folder.

    Raises:
        GrantError: If the file has no such list, or its layout doesn't let Hachi change it.
    """
    config = read_rules(path).get("filesystem", PermissionNode()).config
    if key not in config:
        raise GrantError(
            f"Hachi can't find {key} in the filesystem section of {path}. "
            "Run `hachi permissions --reset` to write the file again."
        )
    before = split_items(config[key])
    if before == ["*"] or folder in before:
        return before
    if not save_user_rule(path, f"filesystem.{key}", ", ".join([*before, folder])):
        raise GrantError(f"Hachi can't change {path} safely, so nothing was changed.")
    return before


def _replace_unreadable(path: Path, tier: str, folders: list[str] | None) -> TierChange:
    """Write a new file, and keep the old one next to it and its blocked folders in force."""
    old_text = path.read_text(encoding="utf-8", errors="replace")
    backup = path.with_name(f"{path.name}.bak")
    shutil.copy2(path, backup)
    logger.warning("Hachi couldn't read %s, so it kept a copy at %s.", path, backup)
    text = generate_permissions_og(tier, folders)
    saved = parse_rules(text)
    blocked = saved["filesystem"].config["blocked_paths"]
    for match in _BLOCKED_FOLDERS.finditer(old_text):
        blocked = add_items(blocked, match[1])
    rules = set_by_user(saved, "filesystem.blocked_paths", blocked)
    write_permissions(path, _with_rules(text, saved, rules))
    return TierChange(backup=backup)


def _with_rules(text: str, saved: Rules, rules: Rules) -> str:
    """Return *text* with the values of *rules* that differ from the *saved* ones."""
    old_tier, tier = tier_of(saved, _TIER_DEFAULTS), tier_of(rules, _TIER_DEFAULTS)
    lines = text.replace(f"Currently set to: {old_tier}", f"Currently set to: {tier}").split("\n")
    changes = {
        (section, key): value
        for section, node in rules.items()
        for key, value in node.config.items()
        if saved.get(section, PermissionNode()).config.get(key) != value
    }
    starts: dict[str, int] = {}
    for index, section, key in _config_lines(lines):
        if key is None:
            starts[section] = index
        elif (section, key) in changes:
            lines[index] = f"{key}={changes[section, key]}"
    present = {(section, key) for _index, section, key in _config_lines(lines)}
    missing = [(place, value) for place, value in changes.items() if place not in present]
    for (section, key), value in missing:
        if section in starts:
            lines[starts[section]] += f"\n{key}={value}"
        else:
            starts[section] = len(lines) + 1
            lines += [f"::node[{section}]", "::config", ""]
            lines[starts[section]] += f"\n{key}={value}"
    return "\n".join(lines)


def _config_lines(lines: Sequence[str]) -> Iterator[tuple[int, str, str | None]]:
    """Yield the position, section, and key of each rule, with no key where a section starts."""
    section, is_config = "", False
    for index, line in enumerate(lines):
        if node := _NODE.match(line):
            section, is_config = node[1].strip(), False
        elif _BLOCK.match(line):
            is_config = line.startswith("::config")
            if is_config and section:
                yield index, section, None
        elif is_config and section and not line.lstrip().startswith("#"):
            key = line.partition("=" if "=" in line else ":")[0].strip()
            if key:
                yield index, section, key


def _says(saved: Rules, rules: Rules) -> bool:
    """Whether the file holds *rules*, so that an unusual layout can't drop one of them."""
    return all(
        saved.get(section, PermissionNode()).config.get(key) == value
        for section, node in rules.items()
        for key, value in node.config.items()
    )


def _describe(rules: Rules) -> tuple[str, ...]:
    users = user_rules(rules)
    return tuple(words for name, words in _RULE_NAMES.items() if name in users)
