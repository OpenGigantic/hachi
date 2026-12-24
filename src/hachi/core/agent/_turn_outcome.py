"""How a turn ended, read from the reply that the execution loop returned.

The loop doesn't raise when something stops a turn. It returns a reply that starts with
a marker, or ends with a note when the model's answer isn't whole.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable

    from hachi.core.llm import LLMResponse, Message

# ExecutionLoop.run() does NOT raise when max_iterations is exhausted. It
# returns this prefix in a partial-summary string instead (see run()'s
# SESSION_ITERATION_LIMIT branch). Callers that need to tell "the task
# finished" from "the loop was cut off mid-task" (e.g. SubAgentRuntime
# mapping this to a non-SUCCESS status) must check for this prefix on the
# returned string. There is no exception to catch.
INCOMPLETE_RESULT_PREFIX = "[INCOMPLETE]"

# The history says with one of these where a turn ended early, after the text that had arrived.
STOPPED_HERE = "[The user stopped this answer here.]"
OUT_OF_TIME_HERE = "[The time for this answer was over here.]"
SPENDING_LIMIT_HERE = "[A spending limit ended this answer here.]"

# BB-114: ends a returned answer that the output-token limit cut off.
_CUT_OFF_NOTE = (
    "\n\n[Response truncated: the model reached its output-token limit. "
    "Reply 'continue' for the rest.]"
)
# BB-376: ends a returned answer that broke off, followed by the reason.
_BROKEN_OFF_NOTE = "[Response incomplete: "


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
    BROKEN_OFF = "broken_off"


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
    if reply.endswith(_CUT_OFF_NOTE):
        return TurnOutcome.CUT_OFF
    last_paragraph = reply.rpartition("\n\n")[2]
    if last_paragraph.startswith(_BROKEN_OFF_NOTE) and last_paragraph.endswith("]"):
        return TurnOutcome.BROKEN_OFF
    return TurnOutcome.FINISHED if reply.strip() else TurnOutcome.EMPTY


def is_from_model(content: object) -> bool:
    """Return whether a message with *content* has more in it than where the turn ended."""
    notes = (STOPPED_HERE, OUT_OF_TIME_HERE, SPENDING_LIMIT_HERE)
    return all(content != [{"type": "text", "text": note}] for note in notes)


def count_whole_steps(history: Iterable[Message]) -> int:
    """Return how many steps of the model a turn carried out.

    A step that a spending limit cut short isn't one of them. The model may have written
    something, but none of its tools ran (BB-585).
    """
    answers = [message.content for message in history if message.role == "assistant"]
    return sum(not _ends_at_spending_limit(content) for content in answers)


def _ends_at_spending_limit(content: str | list[dict[str, Any]]) -> bool:
    if isinstance(content, str) or not content:
        return False
    return str(content[-1].get("text", "")).endswith(SPENDING_LIMIT_HERE)


def stop_detail(reply: str, outcome: TurnOutcome) -> tuple[str, str]:
    """Return what a stopped turn's reply says about its cause, and the model's text in it.

    Only a spending limit and a wait have a cause to name. Only a turn that a person or a
    limit stopped has text from the model.
    """
    after_marker = reply.partition("]")[2].strip()
    if outcome is TurnOutcome.SUSPENDED:
        return after_marker, ""
    if outcome in {TurnOutcome.SPENDING_LIMIT, TurnOutcome.TIME_LIMIT}:
        cause, _, text = after_marker.partition(" Partial: ")
        return (cause if outcome is TurnOutcome.SPENDING_LIMIT else ""), text
    return "", after_marker if outcome is TurnOutcome.CANCELLED else ""


def unfinished_note(response: LLMResponse) -> str:
    """Return what to add to an answer that isn't whole, or an empty string."""
    if response.interruption:
        reason = " ".join(response.interruption.split())
        return f"\n\n{_BROKEN_OFF_NOTE}{reason} Reply 'continue' for the rest.]"
    return _CUT_OFF_NOTE if response.stop_reason in {"max_tokens", "length"} else ""
