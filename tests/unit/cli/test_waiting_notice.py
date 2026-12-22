"""The notice that ``hachi run`` shows while the model is silent (BB-356)."""

from __future__ import annotations

import queue

from hachi.cli.waiting_notice import WaitingNotice
from hachi.core.events import TEXT_STREAM, THINKING

SOON = 0.01
NEVER = 3600.0


def test_long_silence_is_announced_again_and_again() -> None:
    """BB-356: ``hachi run`` showed nothing for three minutes."""
    said: queue.Queue[str] = queue.Queue()

    with WaitingNotice(said.put, first_after=SOON, repeat_every=SOON) as notice:
        notice.on_event(THINKING, {"iteration": 1})
        lines = [said.get(timeout=30), said.get(timeout=30)]

    assert all("waiting for the model" in line and "Ctrl+C" in line for line in lines)


def test_model_that_answers_in_time_is_not_announced() -> None:
    said: queue.Queue[str] = queue.Queue()

    with WaitingNotice(said.put, first_after=NEVER) as notice:
        notice.on_event(THINKING, {"iteration": 1})
        notice.on_event(TEXT_STREAM, {"text": "Hello"})

    assert said.empty()


def test_no_notice_before_the_model_is_asked() -> None:
    said: queue.Queue[str] = queue.Queue()

    with WaitingNotice(said.put, first_after=0.0, repeat_every=0.0):
        pass

    assert said.empty()
