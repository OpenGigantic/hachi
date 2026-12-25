"""Read the rules in a permissions file, and carry them from one tier to another.

A rule the user changed stays, and a rule that is still the old tier's default becomes the
new tier's default. The file records which rules are the user's, because after a few changes
a user's value can equal some tier's default (BB-371).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from hachi.core.security._read_only_tier import is_read_only

logger = logging.getLogger(__name__)

TIER_SECTION = "device_access"
_FALLBACK_TIER = "sandbox"
_USER_RULES = "user_rules"
_EVERYTHING = "*"

Defaults = Mapping[str, Mapping[str, Mapping[str, str]]]


@dataclass(frozen=True)
class PermissionNode:
    """One section of a permissions file, such as ``filesystem``."""

    config: Mapping[str, str] = field(default_factory=dict)


Rules = dict[str, PermissionNode]


def read_rules(path: Path) -> Rules:
    """Read each section of the permissions file at *path*.

    A missing file, or one that can't be parsed, has no sections, and so the strictest tier.
    """
    if not path.exists():
        return {}
    try:
        return parse_rules(path.read_text(encoding="utf-8"))
    except Exception as exc:  # A file nobody can read must not stop Hachi; it only restricts it.
        logger.error("Failed to parse device permissions: %s", exc)
        return {}


def parse_rules(text: str) -> Rules:
    """Read each section of the *text* of a permissions file.

    Raises:
        ValueError: If it can't be parsed.
    """
    from hachi.og_engine.parser import parse_og_text

    return {node.name: PermissionNode(node.config) for node in parse_og_text(text, "").nodes}


def parse_csv(raw: str) -> tuple[str, ...]:
    """Parse a comma-separated string into a tuple of stripped values."""
    if not raw or not raw.strip():
        return ()
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def is_unc(raw: str) -> bool:
    r"""Return True if *raw* is a Windows UNC path (``\\server\share`` or ``//server/share``)."""
    stripped = raw.strip()
    return stripped.startswith("\\\\") or stripped.startswith("//")


def tier_of(rules: Rules, defaults: Defaults) -> str:
    """Return the tier that *rules* name, or the strictest one if they name none."""
    tier = rules.get(TIER_SECTION, PermissionNode()).config.get("tier", _FALLBACK_TIER)
    return tier if tier in defaults else _FALLBACK_TIER


def limit_rules(rules: Rules, at_most: Iterable[str], defaults: Defaults) -> Rules:
    """Return *rules* as they apply in the strictest of their own tier and *at_most*.

    Without any rules, as from a missing file, only *at_most* counts, if it names a tier.

    Args:
        rules: The rules in the file.
        at_most: Tiers that the result may not be looser than. An unknown one is the strictest.
        defaults: The default rules of every tier, strictest first.
    """
    order = list(defaults)
    known = [tier if tier in defaults else _FALLBACK_TIER for tier in at_most]
    own = [tier_of(rules, defaults)] if rules or not known else []
    strictest = min([*own, *known], key=order.index)
    return rules_for_tier(rules, strictest, defaults)


def split_items(value: str) -> list[str]:
    """Split a comma-separated rule into its items."""
    return [item.strip() for item in value.split(",") if item.strip()]


def read_back(item: str) -> list[str]:
    """Return the items that a permissions file gives back after *item* is saved in a list."""
    text = item.encode("utf-8", "replace").decode("utf-8")
    rules = parse_rules(f"::node[section]\n::config\nitems={text}\n")
    return split_items(rules["section"].config.get("items", ""))


def add_items(value: str, more: str) -> str:
    """Return *value* with the items of *more* that it doesn't have yet."""
    present = _as_set(value)
    return ", ".join(
        [*split_items(value), *(m for m in split_items(more) if _key(m) not in present)]
    )


def user_rules(rules: Rules) -> frozenset[str]:
    """Return the rules that the user set, such as ``filesystem.allowed_paths``."""
    recorded = rules.get(TIER_SECTION, PermissionNode()).config.get(_USER_RULES, "")
    return frozenset(split_items(recorded))


def set_by_user(rules: Rules, name: str, value: str) -> Rules:
    """Return *rules* with the rule *name* set to a *value* that the user chose."""
    section, _, key = name.partition(".")
    changed = _with_values(rules, section, {key: value})
    names = ", ".join(sorted(user_rules(rules) | {name}))
    return _with_values(changed, TIER_SECTION, {_USER_RULES: names})


def rules_for_tier(rules: Rules, tier: str, defaults: Defaults) -> Rules:
    """Return *rules* as they apply in *tier*.

    A folder that is blocked stays blocked, even one that the new tier wouldn't block. ``*``
    isn't carried over, because it means everything the old tier allowed.

    Args:
        rules: The rules in the file.
        tier: The tier to change to.
        defaults: The default rules of every tier.
    """
    old_tier = tier_of(rules, defaults)
    if tier == old_tier:
        return rules
    users = set(user_rules(rules))
    result = _with_values(rules, TIER_SECTION, {"tier": tier})
    for section, new_values in defaults[tier].items():
        values = {}
        for key, new_default in new_values.items():
            old_default = defaults[old_tier][section][key]
            current = rules.get(section, PermissionNode()).config.get(key, old_default)
            name = f"{section}.{key}"
            if _is_from_user(key, current, old_default, old_tier):
                users.add(name)
            is_kept = name in users and current != _EVERYTHING
            values[key] = _carry(key, current, new_default, is_kept=is_kept)
        result = _with_values(result, section, values)
    if result.get("mcp_servers", PermissionNode()).config.get("allowed_servers") == _EVERYTHING:
        result = _with_values(result, "mcp_servers", {"allowed_servers": ""})
    if users:
        result = _with_values(result, TIER_SECTION, {_USER_RULES: ", ".join(sorted(users))})
    return result


def _is_from_user(key: str, current: str, default: str, tier: str) -> bool:
    if is_read_only(tier) and key in {"allow_write", "allow_delete"}:
        # The tier ignores these, and older sandbox files say allow_write=true.
        return False
    return current != _EVERYTHING and _as_set(current) != _as_set(default)


def _carry(key: str, current: str, new_default: str, *, is_kept: bool) -> str:
    if key == "blocked_paths" or (key == "blocked_commands" and is_kept):
        return add_items(current, new_default)
    return current if is_kept else new_default


def _with_values(rules: Rules, section: str, values: Mapping[str, str]) -> Rules:
    old = rules.get(section, PermissionNode()).config
    # The parser strips each value, and one default ends in a space.
    new = {key: value.strip() for key, value in values.items()}
    return {**rules, section: PermissionNode({**old, **new})}


def _key(item: str) -> str:
    return str(Path(item).expanduser())


def _as_set(value: str) -> frozenset[str]:
    return frozenset(_key(item) for item in split_items(value))
