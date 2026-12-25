"""TurnLog keeps a bounded record of a session's turns and of the turns rewound away."""

from __future__ import annotations

from hachi.core.llm import Message
from hachi.core.memory import MemoryManager
from hachi.gateway.turn_rewind import TurnLog, TurnMark


def _mark(turn_id: str) -> TurnMark:
    return TurnMark(
        turn_id=turn_id,
        user_message=Message(role="user", content=turn_id),
        first_row_id=1,
        checkpoint=MemoryManager().capture_turn_checkpoint(),
    )


def _ids(marks: list[TurnMark]) -> list[str]:
    return [mark.turn_id for mark in marks]


def test_from_turn_returns_the_turn_and_every_turn_after_it() -> None:
    log = TurnLog()
    for turn_id in ("t1", "t2", "t3"):
        log.record(_mark(turn_id))

    assert _ids(log.from_turn("t2")) == ["t2", "t3"]
    assert log.from_turn("unknown") == []


def test_the_log_forgets_its_oldest_turns_beyond_its_limit() -> None:
    log = TurnLog(max_turns=2)
    for turn_id in ("t1", "t2", "t3"):
        log.record(_mark(turn_id))

    assert log.from_turn("t1") == []
    assert _ids(log.from_turn("t2")) == ["t2", "t3"]


def test_dropped_turns_are_remembered_as_rewound() -> None:
    log = TurnLog()
    for turn_id in ("t1", "t2", "t3"):
        log.record(_mark(turn_id))

    log.drop(log.from_turn("t2"))

    assert _ids(log.from_turn("t1")) == ["t1"]
    assert log.from_turn("t2") == []
    assert log.was_rewound("t2")
    assert log.was_rewound("t3")
    assert not log.was_rewound("t1")


def test_the_log_forgets_its_oldest_rewound_ids_beyond_its_limit() -> None:
    log = TurnLog(max_turns=2)
    for turn_id in ("t1", "t2"):
        log.record(_mark(turn_id))
    log.drop(log.from_turn("t1"))
    log.record(_mark("t3"))

    log.drop(log.from_turn("t3"))

    assert not log.was_rewound("t1")
    assert log.was_rewound("t2")
    assert log.was_rewound("t3")
