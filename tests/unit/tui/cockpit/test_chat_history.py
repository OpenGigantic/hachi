"""BB-437: what the chat shows of a saved conversation."""

from __future__ import annotations

from hachi.client.sse import RuntimeEvent
from hachi.tui.cockpit.chat_history import read_history


def _event(event_type: str, **payload: object) -> RuntimeEvent:
    return RuntimeEvent(1, event_type, payload, "")


def _exchange(question: str, answer: str) -> list[RuntimeEvent]:
    return [
        _event("session.turn.started", user_text=question),
        _event("text.stream.delta", text=answer),
        _event("session.chat.completed", outcome="finished"),
    ]


def _shown(events: list[RuntimeEvent]) -> list[tuple[str, str]]:
    return [(message.speaker, message.text) for message in read_history(events)]


def test_a_stopped_turn_keeps_its_text_and_says_why_it_ended() -> None:
    events = [
        _event("session.turn.started", user_text="write"),
        _event("text.stream.delta", text="Once upon"),
        _event("session.chat.completed", outcome="cancelled", notice="You stopped it."),
    ]

    assert _shown(events) == [("you", "write"), ("hachi", "Once upon\n\nYou stopped it.")]


def test_a_saved_tool_call_is_shown_as_finished() -> None:
    events = [
        _event("session.turn.started", user_text="look"),
        _event("tool.call.completed", name="read_file", result_preview="line 1"),
        _event("text.stream.delta", text="Done."),
        _event("session.chat.completed", outcome="finished"),
    ]

    assert _shown(events) == [
        ("you", "look"),
        ("tool", "✓ read_file  line 1"),
        ("hachi", "Done."),
    ]


def test_a_long_conversation_shows_its_newest_messages() -> None:
    events = [event for n in range(60) for event in _exchange(f"question {n}", f"answer {n}")]

    shown = _shown(events)

    assert shown[0] == ("note", "… 10 earlier messages and their answers")
    assert shown[1] == ("you", "question 10")
    assert shown[-1] == ("hachi", "answer 59")
    assert len(shown) == 101


def test_an_empty_conversation_shows_nothing() -> None:
    assert _shown([]) == []
