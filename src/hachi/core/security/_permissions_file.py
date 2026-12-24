"""Change one thing in the user's permissions file, and nothing else that they wrote."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.security._permissions import _TIER_DEFAULTS, generate_permissions_og
from hachi.core.security._tier_rules import (
    TIER_SECTION,
    PermissionNode,
    add_items,
    read_rules,
    rules_for_tier,
    set_by_user,
    tier_of,
    user_rules,
)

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


def read_permissions_tier(path: Path) -> str | None:
    """Return the tier that the permissions file names, or None if it names none."""
    rules = read_rules(path)
    if "tier" not in rules.get(TIER_SECTION, PermissionNode()).config:
        return None
    return rules[TIER_SECTION].config["tier"]


def set_permissions_tier(path: Path, tier: str, folders: Sequence[str] | None = None) -> TierChange:
    """Put *tier* into the permissions file at *path*, and keep the user's own rules.

    Comments, extra sections, and every value the user changed stay as they are. A folder
    that was blocked is still blocked afterward. A file that can't be read is kept as a copy.

    Args:
        path: The permissions file. It is created if it doesn't exist.
        tier: ``sandbox``, ``guided``, or ``unrestricted``.
        folders: The allowed folders, if the user chose them too.

    Returns:
        What was kept, so that the caller can say so.
    """
    chosen = list(folders) if folders else None
    if not path.exists():
        _write(path, generate_permissions_og(tier, chosen))
        return TierChange()
    saved = read_rules(path)
    if "tier" in saved.get(TIER_SECTION, PermissionNode()).config:
        rules = rules_for_tier(saved, tier, _TIER_DEFAULTS)
        if chosen:
            rules = set_by_user(rules, _ALLOWED_FOLDERS, ", ".join(chosen))
        _write(path, _with_rules(path.read_text(encoding="utf-8"), saved, rules))
        if _says(read_rules(path), rules):
            return TierChange(kept=_describe(rules))
    return _replace_unreadable(path, tier, chosen)


def save_user_rule(path: Path, name: str, value: str) -> bool:
    """Set one rule in the permissions file at *path* to a value that the user chose.

    Args:
        path: The permissions file.
        name: The rule, such as ``filesystem.allowed_paths``.
        value: Its new value.

    Returns:
        Whether the file holds the rule now. If its layout doesn't allow that, the file is
        left as it was.
    """
    text = path.read_text(encoding="utf-8")
    saved = read_rules(path)
    rules = set_by_user(saved, name, value)
    _write(path, _with_rules(text, saved, rules))
    if _says(read_rules(path), rules):
        return True
    _write(path, text)
    return False


def _replace_unreadable(path: Path, tier: str, folders: list[str] | None) -> TierChange:
    """Write a new file, and keep the old one next to it and its blocked folders in force."""
    old_text = path.read_text(encoding="utf-8", errors="replace")
    backup = path.with_name(f"{path.name}.bak")
    path.replace(backup)
    logger.warning("Hachi couldn't read %s, so it kept a copy at %s.", path, backup)
    text = generate_permissions_og(tier, folders)
    _write(path, text)
    saved = read_rules(path)
    blocked = saved["filesystem"].config["blocked_paths"]
    for match in _BLOCKED_FOLDERS.finditer(old_text):
        blocked = add_items(blocked, match[1])
    _write(path, _with_rules(text, saved, set_by_user(saved, "filesystem.blocked_paths", blocked)))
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


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    unfinished = path.with_name(f"{path.name}.tmp")
    unfinished.write_text(text, encoding="utf-8")
    unfinished.replace(path)
