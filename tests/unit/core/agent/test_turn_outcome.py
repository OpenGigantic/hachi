"""How a turn ended, as its reply says it."""

from __future__ import annotations

import pytest

from hachi.core.agent import TurnOutcome, read_ending, turn_outcome


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        ("All done.", TurnOutcome.FINISHED),
        ("The log says [CANCELLED] twice.", TurnOutcome.FINISHED),
        (" \n", TurnOutcome.EMPTY),
        ("[DECLINED]", TurnOutcome.DECLINED),
        ("[DECLINED] It could enable harm.", TurnOutcome.DECLINED),
        ("[BUDGET LIMIT REACHED] session cost cap", TurnOutcome.SPENDING_LIMIT),
        ("[INCOMPLETE] The task reached the limit", TurnOutcome.STEP_LIMIT),
        ("[TIME LIMIT REACHED] Turn exceeded 600s", TurnOutcome.TIME_LIMIT),
        ("[CANCELLED]", TurnOutcome.CANCELLED),
        ("[WORKFLOW SUSPENDED] waiting for a reply", TurnOutcome.SUSPENDED),
        ("half\n\n[Response incomplete: it broke off.]", TurnOutcome.BROKEN_OFF),
        ("It said:\n\n[Response incomplete: it broke off.]\n\nWhy?", TurnOutcome.FINISHED),
    ],
)
def test_reply_says_how_the_turn_ended(reply: str, outcome: TurnOutcome) -> None:
    """BB-1354: ``hachi run`` took every one of these for a finished task."""
    assert turn_outcome(reply) is outcome


@pytest.mark.parametrize(
    ("reply", "text", "notice"),
    [
        (
            "[TIME LIMIT REACHED] Turn exceeded 600s wall-clock limit. Partial: first half",
            "first half",
            "Hachi stopped before the task was finished, because it reached the time limit for "
            "one turn. Reply 'continue' to go on from there, or give it a smaller task.",
        ),
        (
            "[WORKFLOW SUSPENDED] waiting for the build",
            "",
            "The task is waiting for something before it can go on. Waiting for the build. "
            "Reply 'continue' once that is done.",
        ),
        ("All done.", "All done.", ""),
    ],
    ids=["time-limit", "waiting", "finished"],
)
def test_a_chat_shows_the_models_text_and_a_notice(reply: str, text: str, notice: str) -> None:
    """BB-374: a chat showed the marker, or nothing."""
    ending = read_ending(reply)
    assert (ending.text, ending.notice) == (text, notice)
