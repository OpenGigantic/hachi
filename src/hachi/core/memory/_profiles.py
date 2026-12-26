"""The user and agent profiles kept in the ``.og`` memory files.

The user profile lives in ``profile.og`` as ``preference`` nodes and the agent's
directives in ``agent.og`` as ``rule`` nodes, the files MemoryWriter routes those
roles to. Someone, the user or the agent, asks for a fact to be saved, or Hachi saves it on
its own from a chat. A profile holds at most 200 facts of the first kind, so the agent
curates them instead of piling them up. Every prompt carries 25 facts, those that were asked
for first. Every fact passes the memory guard before it is written.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Literal

from hachi.core.memory._writer import MemoryNode

if TYPE_CHECKING:
    from hachi.core.memory._index import MemoryIndex
    from hachi.core.memory._writer import MemoryWriter

Profile = Literal["user", "agent"]

# The most facts that a profile holds by request. Facts from chats don't count (BB-389).
PROFILE_LIMIT = 200
# The categories the structured profile tool files a user's facts under.
PROFILE_CATEGORIES: frozenset[str] = frozenset({"identity", "preferences", "routines", "knowledge"})
LIMIT_REACHED = "LIMIT_REACHED"

_FILES: dict[Profile, str] = {"user": "profile", "agent": "agent"}
_ROLES: dict[Profile, str] = {"user": "preference", "agent": "rule"}
_PREFIXES: dict[Profile, str] = {"user": "pref", "agent": "rule"}


def profile_file(profile: Profile) -> str:
    """Return the memory file a profile lives in, without ``.og``."""
    return _FILES[profile]


def save_profile_fact(
    writer: MemoryWriter, index: MemoryIndex, profile: Profile, content: str, category: str
) -> str:
    """Write a fact to a profile, unless the profile is full.

    The caller screens the fact with the memory guard first.

    Saving a fact the profile already holds updates it and doesn't count against the
    limit, because the node is named after a hash of its text.

    Args:
        writer: The writer for the memory files, with ``index`` attached.
        index: The keyword index over the memory files.
        profile: ``user`` or ``agent``.
        content: The fact.
        category: Stored with the fact as a keyword, such as ``preference``.

    Returns:
        The fact's id, or ``LIMIT_REACHED`` when 200 other facts were saved by request.
    """
    node = profile_node(profile, content, category)
    fact_id = f"{_FILES[profile]}:{node.name}"
    if count_profile(index, profile) >= PROFILE_LIMIT and not index.read_nodes([fact_id]):
        return LIMIT_REACHED
    writer.write_nodes([node])
    return fact_id


def profile_node(profile: Profile, content: str, category: str, updated: str = "") -> MemoryNode:
    """Return the node that holds a profile fact, named after a hash of its text.

    Args:
        profile: ``user`` or ``agent``.
        content: The fact.
        category: Stored with the fact as a keyword, such as ``preference``.
        updated: When the fact was saved, as an ISO 8601 time; empty means now.

    Returns:
        The node, which MemoryWriter writes to ``profile.og`` or ``agent.og``.
    """
    name = f"{_PREFIXES[profile]}-{hashlib.sha256(content.encode('utf-8')).hexdigest()[:12]}"
    return MemoryNode(
        name=name, role=_ROLES[profile], dense=content, keywords=[category], updated=updated
    )


def count_profile(index: MemoryIndex, profile: Profile) -> int:
    """Return how many of a profile's facts count toward its limit."""
    return index.count_file_nodes(_FILES[profile], with_chats=False)
