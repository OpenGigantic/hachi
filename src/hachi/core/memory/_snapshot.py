"""The long-term memory block at the start of each turn.

Each turn's system prompt carries what Hachi knows independent of the question: the
user's profile, the agent's directives, and the newest workspace facts, built here
from the ``.og`` memory files.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from hachi.core.security import scan as guard_scan

if TYPE_CHECKING:
    from hachi.core.memory._index import MemoryIndex

logger = logging.getLogger(__name__)

_RECENT_FACTS = 8
# How many facts of each profile are in every prompt. Recall finds the others.
_PROFILE_FACTS = 25
_INDENT = "  "
_ALL_FACTS = (-1, -1)  # For SQLite, a negative limit is none.

_USER_HEADING = "## User Profile"
_AGENT_HEADING = "## Agent Persona Directives (Evolution Protocol)"
_FACTS_HEADING = "## Known Context"  # prose: ignore


def _safe(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Drop facts the memory guard flags, since the files can be edited by hand."""
    kept = []
    for row in rows:
        is_safe, threat_id = guard_scan(row["content"])
        if is_safe:
            kept.append(row)
        else:
            logger.warning(
                "MemoryGuard blocked a snapshot fact: threat=%s id=%s", threat_id, row["id"]
            )
    return kept


def _with_date(row: dict[str, str]) -> str:
    """Write a fact with its day, which tells the model which of two facts is current."""
    return f"{row['content']} ({row['timestamp'][:10]})"


def continue_snapshot(index: MemoryIndex, kept: str) -> tuple[str, str]:
    """Return the block for a chat that goes on, and the facts that are new since then.

    A model provider reads a prompt from its cache only up to the first change. So the block
    stays as it is while facts are only added, and is built again when one of them is
    forgotten or changed.

    Args:
        index: The keyword index over the memory files.
        kept: The block of the previous turn, or an empty text in a new chat.

    Returns:
        The block, and each new fact, written as in the block.
    """
    current = file_snapshot(index)
    before = set(_list_facts(kept))
    gone = before.difference(_list_facts(current))
    # Newer facts push old ones out of the block, but these are still saved.
    if not before or gone.difference(_list_facts(_build(index, *_ALL_FACTS)) if gone else ()):
        return current, ""
    return kept, "\n".join(line for line in _list_facts(current) if line not in before)


def _write_fact(text: str) -> str:
    """Write a fact as an item of a list, whose further lines are indented."""
    return "- " + text.replace("\n", "\n" + _INDENT)


def _list_facts(block: str) -> list[str]:
    """Return the facts in a block, each with all of its lines."""
    facts: list[str] = []
    for line in block.split("\n"):
        if line.startswith("- "):
            facts.append(line)
        elif line.startswith(_INDENT) and facts:
            facts[-1] += "\n" + line
    return facts


def file_snapshot(index: MemoryIndex) -> str:
    """Build the memory block from the ``.og`` memory files.

    The user profile comes from ``profile.og`` and from the facts elsewhere that matter in
    most conversations (BB-1446), the agent's directives from ``agent.og``, and the facts
    from the newest fact and task nodes elsewhere.

    Args:
        index: The keyword index over the memory files.

    Returns:
        The user profile, the agent's directives, and the newest facts, each under its
        heading, or an empty string when the files
        hold none of them.
    """
    return _build(index, _PROFILE_FACTS, _RECENT_FACTS)


def _build(index: MemoryIndex, of_profile: int, recent: int) -> str:
    """Build the block with up to so many facts of each profile, and so many recent ones."""
    parts = []
    profile = _safe(index.read_user_facts(of_profile))
    if profile:
        lines = [_write_fact(f"[{row['category']}] {_with_date(row)}") for row in profile]
        parts.append(_USER_HEADING + "\n" + "\n".join(lines))
    directives = _safe(index.read_file_nodes("agent", of_profile, requested_first=True))
    if directives:
        lines = [_write_fact(f"[{row['id']}] {row['content']}") for row in directives]
        parts.append(_AGENT_HEADING + "\n" + "\n".join(lines))
    shown = {row["id"] for row in profile}
    facts = [r for r in _safe(index.read_recent_facts(recent)) if r["id"] not in shown]
    if facts:
        lines = [_write_fact(_with_date(row)) for row in facts]
        parts.append(_FACTS_HEADING + "\n" + "\n".join(lines))
    return "\n\n".join(parts)
