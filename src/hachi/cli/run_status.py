"""The exit status of ``hachi run "<task>"``, and what to tell the user about it."""

from __future__ import annotations

from enum import IntEnum

from hachi.core.agent import TurnEnding, TurnOutcome, what_happened


class RunStatus(IntEnum):
    """What a script can learn from the exit status of a one-shot run."""

    FINISHED = 0
    FAILED = 1
    WRONG_USAGE = 2
    STOPPED = 3


# What to do next on the command line, for each outcome other than a finished task.
_NEXT_STEPS = {
    TurnOutcome.EMPTY: (
        "Run the task again, or choose another model with provider.model in settings.toml."
    ),
    TurnOutcome.DECLINED: (
        "Say it in other words, or choose another model with provider.model in settings.toml."
    ),
    TurnOutcome.SPENDING_LIMIT: (
        "The reply names the limit. Raise it in settings.toml, then run the task again."
    ),
    TurnOutcome.STEP_LIMIT: (
        "Run hachi run --continue to go on from there, or give it a smaller task."
    ),
    TurnOutcome.TIME_LIMIT: (
        "Run hachi run --continue to go on from there, or give it a smaller task."
    ),
    TurnOutcome.CANCELLED: "Run it again to restart.",
    TurnOutcome.SUSPENDED: "The reply says what. Run hachi run --continue once that is done.",
    TurnOutcome.CUT_OFF: (
        "Raise agent.max_tokens in settings.toml, or run hachi run --continue and ask for the rest."
    ),
    TurnOutcome.WINDOW_FULL: (
        "Run hachi run --once with the rest as a new task, or give it a smaller one."
    ),
    TurnOutcome.BROKEN_OFF: (
        "The reply says why. Run hachi run --continue and ask for the rest, or run the task again."
    ),
}

TOOLS_RAN = "Hachi had already used tools for this task, so check what changed first."


def run_status(outcome: TurnOutcome) -> RunStatus:
    """Return the exit status for a turn that ended with *outcome*."""
    if outcome is TurnOutcome.FINISHED:
        return RunStatus.FINISHED
    has_failed = outcome in {TurnOutcome.EMPTY, TurnOutcome.DECLINED, TurnOutcome.BROKEN_OFF}
    return RunStatus.FAILED if has_failed else RunStatus.STOPPED


def explain(ending: TurnEnding, *, tools_ran: bool) -> str:
    """Say what happened and what to do next.

    Args:
        ending: How the turn ended. A finished turn needs no explanation.
        tools_ran: Whether the turn used a tool, which may have changed something.
    """
    if ending.outcome is TurnOutcome.FINISHED:
        return ""
    next_step = "The reply says how it goes on." if ending.plan else _NEXT_STEPS[ending.outcome]
    explanation = f"{what_happened(ending.outcome)} {next_step}"
    return f"{explanation} {TOOLS_RAN}" if tools_ran else explanation
