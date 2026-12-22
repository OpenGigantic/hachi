"""How a turn ended, read from the reply that the execution loop returned.

The loop doesn't raise when something stops a turn. It returns a reply that starts
with a marker, or ends with one when the model ran out of output tokens.
"""

from __future__ import annotations

from enum import StrEnum

from hachi.core.agent._loop import _TRUNCATED_ANSWER_MARKER, INCOMPLETE_RESULT_PREFIX


class TurnOutcome(StrEnum):
    """How a turn ended."""

    FINISHED = "finished"
    EMPTY = "empty"
    SPENDING_LIMIT = "spending_limit"
    STEP_LIMIT = "step_limit"
    TIME_LIMIT = "time_limit"
    CANCELLED = "cancelled"
    SUSPENDED = "suspended"
    CUT_OFF = "cut_off"


_PREFIXES = {
    "[BUDGET LIMIT REACHED]": TurnOutcome.SPENDING_LIMIT,
    INCOMPLETE_RESULT_PREFIX: TurnOutcome.STEP_LIMIT,
    "[TIME LIMIT REACHED]": TurnOutcome.TIME_LIMIT,
    "[CANCELLED]": TurnOutcome.CANCELLED,
    "[WORKFLOW SUSPENDED]": TurnOutcome.SUSPENDED,
}


def turn_outcome(reply: str) -> TurnOutcome:
    """Return how the turn that produced *reply* ended."""
    for prefix, outcome in _PREFIXES.items():
        if reply.startswith(prefix):
            return outcome
    if reply.endswith(_TRUNCATED_ANSWER_MARKER):
        return TurnOutcome.CUT_OFF
    return TurnOutcome.FINISHED if reply.strip() else TurnOutcome.EMPTY
