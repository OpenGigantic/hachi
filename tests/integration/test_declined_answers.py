"""What Hachi does when a model declines to answer (BB-650).

The stand-in server declines every request that contains the declined text, as Claude does
while that text is in the conversation.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.agent import TurnOutcome, read_ending
from hachi.core.llm import ToolCall
from hachi.core.runtime.forgetting import open_stores
from hachi.gateway.orchestrator import AgentSession
from tests.integration.gateway_restarts import set_tier
from tests.integration.model_server import ModelServer, configure

Boot = Callable[..., AgentSession]

pytestmark = pytest.mark.usefixtures("decoy")


@pytest.fixture(params=["anthropic", "openai-compatible"])
def picky(request: pytest.FixtureRequest, chosen: ModelServer) -> ModelServer:
    """A server whose model declines to talk about padlocks, after a few words."""
    configure(chosen, request.param, "own-model")
    chosen.declines = "padlocks"
    chosen.answer = "Let me see."
    return chosen


def test_a_person_learns_that_the_model_declined(picky: ModelServer, boot: Boot) -> None:
    ending = read_ending(boot().chat("How do padlocks open?"))

    assert ending.outcome is TurnOutcome.DECLINED
    assert ending.text == ""
    assert "The model declined" in ending.notice
    assert "again" not in ending.notice


def test_claude_says_why_it_declined(chosen: ModelServer, boot: Boot) -> None:
    configure(chosen, "anthropic", "own-model")
    chosen.declines = "padlocks"

    assert "It could enable harm." in read_ending(boot().chat("How do padlocks open?")).notice


def test_the_conversation_goes_on_after_a_declined_message(picky: ModelServer, boot: Boot) -> None:
    session = boot()
    session.chat("How do padlocks open?")

    assert session.chat("How are you?") == "Let me see."


def test_a_reopened_conversation_leaves_the_declined_message_out(
    picky: ModelServer, boot: Boot
) -> None:
    session = boot()
    session.chat("My name is Ada.")
    session.chat("How do padlocks open?")
    session.shutdown()

    again = boot(session._session_id)

    assert again.chat("How are you?") == "Let me see."
    assert "How do padlocks open?" in str(again.resumed_transcript)
    [*_, last] = [request["body"] for request in picky.requests if request["stream"]]
    assert "My name is Ada." in last


def test_no_tool_runs_that_came_with_a_declined_answer(chosen: ModelServer, boot: Boot) -> None:
    configure(chosen, "openai-compatible", "own-model")
    chosen.declines = "padlocks"
    chosen.calls = [{"name": "list_roles", "input": {}}]
    session = boot()

    session.chat("How do padlocks open?")

    assert session.loop.last_tool_calls == []


def test_the_conversation_goes_on_after_a_file_that_made_the_model_decline(
    chosen: ModelServer, boot: Boot, tmp_path: Path
) -> None:
    configure(chosen, "openai-compatible", "own-model")
    set_tier("guided", allowed=tmp_path)
    (tmp_path / "locks.txt").write_text("quixobalt", encoding="utf-8")
    chosen.declines = "quixobalt"
    chosen.calls = [{"name": "read_file", "input": {"path": str(tmp_path / "locks.txt")}}]
    session = boot()

    assert read_ending(session.chat("Sum up the file.")).outcome is TurnOutcome.DECLINED
    assert session.loop.last_tool_calls == ["read_file"]
    assert session.chat("How are you?") == chosen.answer


def test_nothing_is_learned_from_a_declined_message(picky: ModelServer, boot: Boot) -> None:
    session = boot()
    session.chat("I open padlocks for a living.")
    session.chat("I live in Pune.")

    first = picky.wait_for("extract_memory_nodes")

    assert "padlocks" not in first["body"]


def test_a_later_conversation_does_not_recall_a_declined_message(
    picky: ModelServer, boot: Boot
) -> None:
    picky.declines = "quixobalt"
    earlier = boot()
    earlier.chat("Which padlocks hold quixobalt?")
    earlier.shutdown()

    assert boot().chat("Which padlocks last long?") == "Let me see."


def test_a_declined_message_is_not_one_to_erase(picky: ModelServer, boot: Boot) -> None:
    """``hachi memory erase-forgotten`` erases only what the user took back."""
    boot().chat("How do padlocks open?")

    with open_stores() as stores:
        assert stores.sessions.turns.read_forgotten() == []


def test_a_sub_agent_whose_task_is_declined_reports_an_error(
    picky: ModelServer, boot: Boot
) -> None:
    task = {"role": "researcher", "task": "Find out how padlocks open."}
    call = ToolCall(id="t1", name="delegate_task", input=task)

    report = str(boot().loop.registry.execute(call))

    assert "Status: error" in report
    assert "Result: [DECLINED]" in report


def test_the_plain_terminal_chat_says_what_to_do(picky: ModelServer) -> None:
    chat = CliRunner().invoke(app, ["run", "--repl"], input="How do padlocks open?\nexit\n")

    assert "Say it in other words" in " ".join(chat.output.split())
    assert "[DECLINED]" not in chat.output
