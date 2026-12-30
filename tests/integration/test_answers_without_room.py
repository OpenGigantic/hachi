"""What Hachi does when a limit of the model ends its answer (BB-651)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from hachi.core.agent import TurnOutcome, turn_outcome
from hachi.core.llm import ToolCall
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, configure

Boot = Callable[..., AgentSession]

pytestmark = pytest.mark.usefixtures("decoy")


@pytest.mark.parametrize("kind", ["anthropic", "openai-compatible"])
def test_thinking_that_uses_up_the_output_limit_names_that_limit(
    chosen: ModelServer, boot: Boot, kind: str
) -> None:
    configure(chosen, kind, "own-model")
    chosen.answer, chosen.stop_reason = "", "max_tokens"

    reply = boot().chat("Prove it.")

    assert turn_outcome(reply) is TurnOutcome.CUT_OFF
    assert "agent.max_tokens" in reply


def test_a_full_context_window_is_named(chosen: ModelServer, boot: Boot) -> None:
    configure(chosen, "anthropic", "own-model")
    chosen.answer, chosen.stop_reason = "The first half", "model_context_window_exceeded"

    reply = boot().chat("Prove it.")

    assert turn_outcome(reply) is TurnOutcome.WINDOW_FULL
    assert reply.startswith("The first half\n\n")
    assert "Go on in a new chat." in reply


def test_a_full_context_window_without_any_text_is_named_too(
    chosen: ModelServer, boot: Boot
) -> None:
    configure(chosen, "anthropic", "own-model")
    chosen.answer, chosen.stop_reason = "", "model_context_window_exceeded"

    assert turn_outcome(boot().chat("Prove it.")) is TurnOutcome.WINDOW_FULL


def test_a_sub_agent_without_room_for_an_answer_reports_an_error(
    chosen: ModelServer, boot: Boot
) -> None:
    configure(chosen, "anthropic", "own-model")
    chosen.answer, chosen.stop_reason = "", "max_tokens"
    call = ToolCall(
        id="t1", name="delegate_task", input={"role": "researcher", "task": "Prove it."}
    )

    report = str(boot().loop.registry.execute(call))

    assert "Status: error" in report
    assert "agent.max_tokens" in report
