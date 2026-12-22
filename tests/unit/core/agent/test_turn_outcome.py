"""How a turn ended, as its reply says it."""

from __future__ import annotations

import pytest

from hachi.core.agent import TurnOutcome, turn_outcome


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        ("All done.", TurnOutcome.FINISHED),
        ("The log says [CANCELLED] twice.", TurnOutcome.FINISHED),
        (" \n", TurnOutcome.EMPTY),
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
    """BB-354: ``hachi run`` took every one of these for a finished task."""
    assert turn_outcome(reply) is outcome
