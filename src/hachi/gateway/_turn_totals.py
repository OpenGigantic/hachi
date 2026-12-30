"""What a session has used so far, which the events at both ends of a turn say."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hachi.core.llm import CostTracker


def read_totals(loop: object) -> dict[str, Any]:
    """Return the session's tokens and cost, as fields of an event. They are None without any.

    Args:
        loop: The session's execution loop, whose cost tracker counts them.
    """
    tracker: CostTracker | None = getattr(loop, "cost_tracker", None)
    spent = None if tracker is None else tracker.snapshot()
    return {
        "input_tokens": spent.input_tokens if spent else None,
        "output_tokens": spent.output_tokens if spent else None,
        "total_tokens": spent.total_tokens if spent else None,
        "estimated_cost_usd": round(spent.estimated_cost_usd, 6) if spent else None,
    }
