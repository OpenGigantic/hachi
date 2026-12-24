"""How a turn ended, read from the reply that the execution loop returned.

The loop doesn't raise when something stops a turn. It returns a reply that starts with
a marker, or ends with a note when the model's answer isn't whole. When the model writes
the same words itself, the reply has a backslash before them, which Markdown doesn't show.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from hachi.core.llm import filled_window, lacked_resources, reached_token_limit, was_declined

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
# The whole reply when that limit left no room for an answer after the model's thinking.
_NO_ROOM_NOTE = (
    "[No answer: the model reached its output-token limit before it wrote one. "
    "Raise agent.max_tokens in settings.toml, or ask for less at once.]"
)
# BB-376: ends a returned answer that broke off, followed by the reason.
_BROKEN_OFF_NOTE = "[Response incomplete: "
_WINDOW_FULL_NOTE = (
    "[Response truncated: the conversation filled the model's context window. Go on in a new chat.]"
)


class TurnOutcome(StrEnum):
    """How a turn ended."""

    FINISHED = "finished"
    EMPTY = "empty"
    DECLINED = "declined"
    SPENDING_LIMIT = "spending_limit"
    STEP_LIMIT = "step_limit"
    TIME_LIMIT = "time_limit"
    CANCELLED = "cancelled"
    SUSPENDED = "suspended"
    CUT_OFF = "cut_off"
    WINDOW_FULL = "window_full"
    BROKEN_OFF = "broken_off"


_DECLINED = "[DECLINED]"
_PREFIXES = {
    _DECLINED: TurnOutcome.DECLINED,
    "[BUDGET LIMIT REACHED]": TurnOutcome.SPENDING_LIMIT,
    INCOMPLETE_RESULT_PREFIX: TurnOutcome.STEP_LIMIT,
    "[TIME LIMIT REACHED]": TurnOutcome.TIME_LIMIT,
    "[CANCELLED]": TurnOutcome.CANCELLED,
    "[WORKFLOW SUSPENDED]": TurnOutcome.SUSPENDED,
}


def _build_place_pattern(before: str) -> re.Pattern[str]:
    """Return the pattern of *before*, where a reply has a marker or a note after it."""
    markers = "|".join(map(re.escape, _PREFIXES))
    notes = "|".join(map(re.escape, ("[Response truncated: ", _BROKEN_OFF_NOTE, "[No answer: ")))
    first = rf"\A{before}(?=\\*(?:{markers}))"
    last_paragraph = rf"(?:\A|(?<=\n\n)){before}(?=\\*(?:{notes})(?!.*\n\n))"
    return re.compile(f"{first}|{last_paragraph}", re.DOTALL)


_PLACE = _build_place_pattern("")
_QUOTED_PLACE = _build_place_pattern(r"\\")


def quote_markers(answer: str) -> str:
    """Return a model's *answer* so that nobody takes it for a turn that Hachi ended."""
    return _PLACE.sub(lambda _: "\\", answer)


def unquote_markers(reply: str) -> str:
    """Return *reply* as the model wrote it."""
    return _QUOTED_PLACE.sub("", reply)


def turn_outcome(reply: str) -> TurnOutcome:
    """Return how the turn that produced *reply* ended."""
    for prefix, outcome in _PREFIXES.items():
        if reply.startswith(prefix):
            return outcome
    if reply.endswith(_CUT_OFF_NOTE) or reply == _NO_ROOM_NOTE:
        return TurnOutcome.CUT_OFF
    last_paragraph = reply.rpartition("\n\n")[2]
    if last_paragraph == _WINDOW_FULL_NOTE:
        return TurnOutcome.WINDOW_FULL
    if last_paragraph.startswith(_BROKEN_OFF_NOTE) and last_paragraph.endswith("]"):
        return TurnOutcome.BROKEN_OFF
    return TurnOutcome.FINISHED if reply.strip() else TurnOutcome.EMPTY


def lacks_answer(reply: str) -> bool:
    """Return whether a turn ended by itself, but without anything that answers it."""
    without = {TurnOutcome.EMPTY, TurnOutcome.DECLINED}
    return turn_outcome(reply) in without or reply in {_NO_ROOM_NOTE, _WINDOW_FULL_NOTE}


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

    Only a spending limit, a wait, and a model that declined have a cause to name. Only a
    turn that a person or a limit stopped has text from the model.
    """
    after_marker = reply.partition("]")[2].strip()
    if outcome in {TurnOutcome.SUSPENDED, TurnOutcome.DECLINED}:
        return after_marker, ""
    if outcome in {TurnOutcome.SPENDING_LIMIT, TurnOutcome.TIME_LIMIT}:
        cause, _, text = after_marker.partition(" Partial: ")
        return (cause if outcome is TurnOutcome.SPENDING_LIMIT else ""), text
    return "", after_marker if outcome is TurnOutcome.CANCELLED else ""


def declined_reply(response: LLMResponse) -> str:
    """Return the reply of a turn that the model declined to answer, or an empty string.

    What the model wrote before that isn't an answer, so the reply leaves it out.
    """
    if not was_declined(response):
        return ""
    return " ".join([_DECLINED, *response.refusal.split()])


def without_declined(messages: Iterable[Message]) -> list[Message]:
    """Leave out each message that the model declined to answer, and the reply to it.

    The other replies are as the model wrote them, ready for its history.
    """
    kept: list[Message] = []
    for message in messages:
        reply = message.content
        if message.role != "assistant" or not isinstance(reply, str):
            kept.append(message)
        elif turn_outcome(reply) is not TurnOutcome.DECLINED:
            kept.append(message.model_copy(update={"content": unquote_markers(reply)}))
        elif kept and kept[-1].role == "user":
            kept.pop()
    return kept


def unfinished_note(response: LLMResponse) -> str:
    """Return what to add to an answer that isn't whole, or an empty string."""
    gave_up = "The provider's server ran out of resources." if lacked_resources(response) else ""
    if interruption := response.interruption or gave_up:
        reason = " ".join(interruption.split())
        return f"\n\n{_BROKEN_OFF_NOTE}{reason} Reply 'continue' for the rest.]"
    if filled_window(response):
        return f"\n\n{_WINDOW_FULL_NOTE}" if response.content else _WINDOW_FULL_NOTE
    if reached_token_limit(response):
        return _CUT_OFF_NOTE if response.content else _NO_ROOM_NOTE
    return ""
