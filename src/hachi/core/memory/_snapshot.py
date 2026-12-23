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


def file_snapshot(index: MemoryIndex) -> str:
    """Build the memory block from the ``.og`` memory files.

    The user profile comes from ``profile.og`` and from the facts elsewhere that matter in
    most conversations (BB-397), the agent's directives from ``agent.og``, and the facts
    from the newest fact and task nodes elsewhere.

    Args:
        index: The keyword index over the memory files.

    Returns:
        The user profile, the agent's directives, and the newest facts, each under its
        heading, or an empty string when the files
        hold none of them.
    """
    parts = []
    profile = _safe(index.read_user_facts(_PROFILE_FACTS))
    if profile:
        lines = [f"- [{row['category']}] {_with_date(row)}" for row in profile]
        parts.append(_USER_HEADING + "\n" + "\n".join(lines))
    directives = _safe(index.read_file_nodes("agent", _PROFILE_FACTS, requested_first=True))
    if directives:
        lines = [f"- [{row['id']}] {row['content']}" for row in directives]
        parts.append(_AGENT_HEADING + "\n" + "\n".join(lines))
    shown = {row["id"] for row in profile}
    facts = [r for r in _safe(index.read_recent_facts(_RECENT_FACTS)) if r["id"] not in shown]
    if facts:
        parts.append(_FACTS_HEADING + "\n" + "\n".join(f"- {_with_date(row)}" for row in facts))
    return "\n\n".join(parts)
