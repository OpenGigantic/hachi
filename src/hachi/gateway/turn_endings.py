"""The fields that tell a client how a turn ended, so that it reads no markers."""

from __future__ import annotations

from hachi.core.agent import TurnEnding


def ending_fields(ending: TurnEnding) -> dict[str, str | None]:
    """Return the ``outcome`` and ``notice`` fields of a reply or a completed event."""
    return {"outcome": ending.outcome.value, "notice": ending.notice or None}
