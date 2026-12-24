"""A question that got no answer is followed by a note, not by the next question (BB-647)."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, configure

Boot = Callable[..., AgentSession]
KIND, MODEL = "openai-compatible", "own-model"

pytestmark = pytest.mark.usefixtures("decoy")


def test_a_question_after_a_failed_call(chosen: ModelServer, boot: Boot) -> None:
    """The chat templates of some local models refused every later question of the chat."""
    configure(chosen, KIND, MODEL)
    session = boot()
    chosen.missing_models.add(MODEL)
    with pytest.raises(httpx.HTTPStatusError):
        session.chat("Is it raining?")
    chosen.missing_models.clear()

    session.chat("Should I take an umbrella?")

    assert _roles_of_last_request(chosen) == ["user", "assistant", "user"]


def test_a_question_after_an_empty_answer(chosen: ModelServer, boot: Boot) -> None:
    configure(chosen, KIND, MODEL)
    session = boot()
    chosen.answer = ""
    session.chat("Is it raining?")
    chosen.answer = "Yes."

    session.chat("Should I take an umbrella?")

    assert _roles_of_last_request(chosen) == ["user", "assistant", "user"]


def test_a_chat_with_an_empty_answer_that_is_opened_again(chosen: ModelServer, boot: Boot) -> None:
    configure(chosen, KIND, MODEL)
    session = boot()
    chosen.answer = ""
    session.chat("Is it raining?")
    chosen.answer = "Yes."
    session.chat("Should I take an umbrella?")
    session.shutdown()

    boot(session._session_id).chat("Thanks!")

    assert _roles_of_last_request(chosen) == ["user", "assistant", "user", "assistant", "user"]


def _roles_of_last_request(server: ModelServer) -> list[str]:
    """Return who wrote each message of the last chat request, without the system prompt."""
    [*_, body] = [request["body"] for request in server.requests if request["stream"]]
    roles = [message["role"] for message in json.loads(body)["messages"]]
    return [role for role in roles if role != "system"]
