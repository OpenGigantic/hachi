"""What ``GET /memory`` answers: the stored facts in groups, and the blocked writes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hachi.core.memory import redact_text
from hachi.core.security import redact_secrets

if TYPE_CHECKING:
    from hachi.core.memory import MemoryProvider


def list_memory(provider: MemoryProvider | None) -> dict[str, Any]:
    """Return what a memory holds, in the shape of ``GET /memory``.

    Args:
        provider: The memory, or None if there is none.

    Returns:
        A dict with ``groups`` (the facts about the user, about Hachi, and about the
        workspace), ``blocked`` (the writes the memory guard refused), and ``proposed``,
        which is always None because nothing proposes changes yet. Secrets are replaced in
        every text, and a fact with one is marked as ``redacted``, because a client that
        saves such a text again would lose the secret.
    """
    if provider is None:
        return {"groups": [], "blocked": [], "proposed": None}
    listing = provider.read_listing()
    groups = [
        {
            "id": group.id,
            "title": group.title,
            "facts": [
                {
                    "id": fact.id,
                    "text": (shown := _hide_secrets(fact.text)),
                    "source": fact.source,
                    "redacted": shown != fact.text,
                }
                for fact in group.facts
            ],
        }
        for group in listing.groups
    ]
    blocked = [
        {"id": b.id, "text": _hide_secrets(b.text), "reason": b.reason} for b in listing.blocked
    ]
    return {"groups": groups, "blocked": blocked, "proposed": None}


def _hide_secrets(text: str) -> str:
    """Replace the secrets that a memory search hides, and those of the scanner."""
    return redact_text(redact_secrets(text)[0])
