"""The transcript keeps the lines of a turn together and in order (BB-433)."""

from __future__ import annotations

from hachi.tui.cockpit.transcript import ChatTurn, Transcript


def _started(*texts: str) -> tuple[Transcript, ChatTurn]:
    """Return a transcript with an open turn that has written *texts*."""
    transcript, turn = Transcript(), ChatTurn()
    transcript.add("you", "question")
    transcript.open_reply(turn)
    for text in texts:
        transcript.add_text(turn, text)
    return transcript, turn


def _shown(transcript: Transcript) -> list[str]:
    return [message.text for message in transcript.messages[1:]]


def test_what_hachi_writes_after_a_tool_is_shown_below_it() -> None:
    transcript, turn = _started("I'll look.")
    transcript.start_tool(turn, "read_file", "{'path': 'a.txt'}")
    transcript.finish_tool(turn, "read_file", "the content")
    transcript.add_text(turn, "It says ")
    transcript.finish_text(turn, "It says hello.", is_whole=False)
    transcript.close(turn)

    assert _shown(transcript) == [
        "I'll look.",
        "✓ read_file  {'path': 'a.txt'}",
        "It says hello.",
    ]


def test_a_tool_that_is_reported_after_the_answer_goes_above_it() -> None:
    transcript, turn = _started("I'll look.")
    transcript.finish_text(turn, "It says hello.", is_whole=False)
    turn.has_final_text = True
    transcript.start_tool(turn, "read_file", "")
    transcript.finish_tool(turn, "read_file", "the content")
    transcript.close(turn)

    assert _shown(transcript) == ["I'll look.", "✓ read_file", "It says hello."]


def test_the_whole_answer_replaces_text_that_differs_from_it() -> None:
    transcript, turn = _started("It says helo.")
    transcript.finish_text(turn, "It says hello.", is_whole=True)

    assert _shown(transcript) == ["It says hello."]


def test_a_tool_without_a_result_is_not_shown_as_running_forever() -> None:
    transcript, turn = _started()
    transcript.start_tool(turn, "run_command", "{'command': 'sleep 60'}")
    transcript.add_paragraph(turn, "The task was stopped.")
    transcript.close(turn)

    assert _shown(transcript) == [
        "✗ run_command  {'command': 'sleep 60'}  (not finished)",
        "The task was stopped.",
    ]


def test_two_open_turns_keep_their_lines_apart() -> None:
    transcript, first = _started("One")
    second = ChatTurn()
    transcript.add("you", "another question")
    transcript.open_reply(second)
    transcript.start_tool(first, "read_file", "")
    transcript.add_text(first, "Done.")
    transcript.add_text(second, "Two")

    assert _shown(transcript) == ["One", "◐ read_file", "Done.", "another question", "Two"]
