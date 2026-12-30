"""What ``GET /memory`` answers: the stored facts in groups, and the blocked writes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hachi.core.memory import MemoryProvider


def list_memory(provider: MemoryProvider | None) -> dict[str, Any]:
    """Return what a memory holds, in the shape of ``GET /memory``.

    Args:
        provider: The memory, or None if there is none.

    Returns:
        A dict with ``groups`` (the facts about the user, about Hachi, and about the
        workspace), ``blocked`` (the writes the memory guard refused), and ``proposed``,
        which is always None because nothing proposes changes yet.
    """
    if provider is None:
        return {"groups": [], "blocked": [], "proposed": None}
    listing = provider.read_listing()
    groups = [
        {
            "id": group.id,
            "title": group.title,
            "facts": [{"id": f.id, "text": f.text, "source": f.source} for f in group.facts],
        }
        for group in listing.groups
    ]
    blocked = [{"id": b.id, "text": b.text, "reason": b.reason} for b in listing.blocked]
    return {"groups": groups, "blocked": blocked, "proposed": None}
