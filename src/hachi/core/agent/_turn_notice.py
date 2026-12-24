"""What to tell a person about a turn that didn't finish its task."""

from __future__ import annotations

import re
from dataclasses import dataclass

from hachi.core.agent._turn_outcome import (
    TurnOutcome,
    stop_detail,
    turn_outcome,
    unquote_markers,
)

_HAPPENED = {
    TurnOutcome.EMPTY: "The model sent an empty reply.",
    TurnOutcome.DECLINED: "The model declined to answer.",
    TurnOutcome.SPENDING_LIMIT: (
        "Hachi stopped before the task was finished, because it reached a spending limit."
    ),
    TurnOutcome.STEP_LIMIT: (
        "Hachi stopped before the task was finished, because it reached the step limit for "
        "one turn."
    ),
    TurnOutcome.TIME_LIMIT: (
        "Hachi stopped before the task was finished, because it reached the time limit for "
        "one turn."
    ),
    TurnOutcome.CANCELLED: "The task was stopped before it was finished.",
    TurnOutcome.SUSPENDED: "The task is waiting for something before it can go on.",
    TurnOutcome.CUT_OFF: "The reply is cut off, because the model reached its output limit.",
    TurnOutcome.WINDOW_FULL: (
        "The reply is cut off, because the conversation filled the model's context window."
    ),
    TurnOutcome.BROKEN_OFF: "The reply is incomplete, because it broke off before the end.",
}

# What to do next in a chat. A reply that is cut off or broke off says it itself.
_NEXT_IN_A_CHAT = {
    TurnOutcome.EMPTY: "Send the message again, or choose another model in the settings.",
    TurnOutcome.DECLINED: (
        "Say it in other words, or choose another model in the settings. "
        "If it declines the next message too, start a new chat."
    ),
    TurnOutcome.SPENDING_LIMIT: "",  # The detail says which limit to raise.
    TurnOutcome.STEP_LIMIT: "Reply 'continue' to go on from there, or give it a smaller task.",
    TurnOutcome.TIME_LIMIT: "Reply 'continue' to go on from there, or give it a smaller task.",
    TurnOutcome.CANCELLED: "Send the message again to restart.",
    TurnOutcome.SUSPENDED: "Reply 'continue' once that is done.",
}

# A note that the gateway added to a reply, and the ones that say what becomes of the task.
_NOTE = re.compile(r"\n+\[(?=Hachi )")
_TASK_NOTE = re.compile(
    r"Hachi (?:couldn't save|couldn't plan|won't go on with|goes on with) this task"
)


@dataclass(frozen=True, slots=True)
class TurnEnding:
    """How a turn ended, in the parts that a chat shows.

    Attributes:
        outcome: How the turn ended.
        text: What the model wrote.
        notice: Why there is no whole answer and what to do next. Empty when ``text`` is
            the answer, or says itself that it isn't whole.
        plan: What becomes of a task that waits, if it doesn't need a reply to go on.
    """

    outcome: TurnOutcome
    text: str
    notice: str = ""
    plan: str = ""

    @property
    def cause(self) -> str:
        """Why the turn didn't finish its task, without what a chat should reply.

        It is empty for a finished turn. Only the notice of a spending limit names a setting,
        so that one is the cause as it is.
        """
        names_setting = self.outcome is TurnOutcome.SPENDING_LIMIT
        said = (what_happened(self.outcome), self.plan)
        return self.notice if names_setting else " ".join(filter(None, said))

    def as_one_text(self) -> str:
        """Return the text and the notice together, for a chat that shows only text."""
        return "\n\n".join(filter(None, (self.text.strip(), self.notice)))


def what_happened(outcome: TurnOutcome) -> str:
    """Say in one sentence how the turn ended, or nothing for a finished turn."""
    return _HAPPENED.get(outcome, "")


def read_ending(reply: str) -> TurnEnding:
    """Split the reply that the execution loop returned into what a chat shows."""
    outcome = turn_outcome(reply)
    if outcome not in _NEXT_IN_A_CHAT:
        return TurnEnding(outcome, unquote_markers(reply))
    said, text = stop_detail(reply, outcome)
    detail, *added = _NOTE.split(said)
    notes = [note.removesuffix("]") for note in added]
    plan = next(filter(_TASK_NOTE.match, notes), "")
    next_step = "" if plan else _NEXT_IN_A_CHAT[outcome]
    sentences = (what_happened(outcome), _as_sentence(detail), next_step, *notes)
    return TurnEnding(outcome, text, " ".join(filter(None, sentences)), plan)


def _as_sentence(detail: str) -> str:
    return f"{detail[0].upper()}{detail[1:].rstrip('.')}." if detail else ""
