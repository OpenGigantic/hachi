"""The exit status of ``hachi run "<task>"``, and what to tell the user about it."""

from __future__ import annotations

from enum import IntEnum

from hachi.core.agent import TurnOutcome


class RunStatus(IntEnum):
    """What a script can learn from the exit status of a one-shot run."""

    FINISHED = 0
    FAILED = 1
    WRONG_USAGE = 2
    STOPPED = 3


# What happened and what to do next, for each outcome other than a finished task.
_EXPLANATIONS = {
    TurnOutcome.EMPTY: (
        "The model sent an empty reply. Run the task again, or choose another model with "
        "provider.model in settings.toml."
    ),
    TurnOutcome.SPENDING_LIMIT: (
        "Hachi stopped before the task was finished, because it reached a spending limit. "
        "The reply names the limit. Raise it in settings.toml, then run the task again."
    ),
    TurnOutcome.STEP_LIMIT: (
        "Hachi stopped before the task was finished, because it reached the step limit for "
        "one turn. Run hachi run --continue to go on from there, or give it a smaller task."
    ),
    TurnOutcome.TIME_LIMIT: (
        "Hachi stopped before the task was finished, because it reached the time limit for "
        "one turn. Run hachi run --continue to go on from there, or give it a smaller task."
    ),
    TurnOutcome.CANCELLED: "The task was stopped before it was finished. Run it again to restart.",
    TurnOutcome.SUSPENDED: (
        "The task is waiting for something before it can go on. The reply says what. Run "
        "hachi run --continue once that is done."
    ),
    TurnOutcome.CUT_OFF: (
        "The reply is cut off, because the model reached its output limit. Raise "
        "agent.max_tokens in settings.toml, or run hachi run --continue and ask for the rest."
    ),
    TurnOutcome.BROKEN_OFF: (
        "The reply is incomplete, because it broke off before the end. The reply says why. "
        "Run hachi run --continue and ask for the rest, or run the task again."
    ),
}

TOOLS_RAN = "Hachi had already used tools for this task, so check what changed first."


def run_status(outcome: TurnOutcome) -> RunStatus:
    """Return the exit status for a turn that ended with *outcome*."""
    if outcome is TurnOutcome.FINISHED:
        return RunStatus.FINISHED
    has_failed = outcome in {TurnOutcome.EMPTY, TurnOutcome.BROKEN_OFF}
    return RunStatus.FAILED if has_failed else RunStatus.STOPPED


def explain(outcome: TurnOutcome, *, tools_ran: bool) -> str:
    """Say what happened and what to do next.

    Args:
        outcome: How the turn ended. A finished turn needs no explanation.
        tools_ran: Whether the turn used a tool, which may have changed something.
    """
    explanation = _EXPLANATIONS.get(outcome, "")
    return f"{explanation} {TOOLS_RAN}" if explanation and tools_ran else explanation
