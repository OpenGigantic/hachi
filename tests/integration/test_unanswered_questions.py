"""A question that got no answer is followed by a note, not by the next question (BB-647)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from hachi.gateway.orchestrator import AgentSession
from tests.integration.gateway_restarts import run_gateway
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


def test_a_failed_turn_before_a_setting_is_saved(chosen: ModelServer) -> None:
    """BB-691: the agent that takes over got the question, and not that a tool had run."""
    configure(chosen, KIND, MODEL)
    with run_gateway() as gateway:
        session = gateway.open_session()
        gateway.say(session, "Hello")
        chosen.calls = [{"name": "list_roles", "input": {}}]
        chosen.during_answer = lambda: chosen.missing_models.add(MODEL)
        assert gateway.post(session, "Which roles are there?").status_code != 200
        chosen.during_answer = lambda: None
        chosen.missing_models.clear()
        gateway.say(session, "Is it raining?")
        saved = gateway.http.put("/config/permissions", json={"permissions": {"tier": "guided"}})
        assert saved.status_code == 200, saved.text

        gateway.say(session, "Should I take an umbrella?")

    roles = _roles_of_last_request(chosen)
    assert len(roles) == 7
    assert roles == [("user", "assistant")[at % 2] for at in range(7)]


def test_the_instructions_of_an_app_are_not_an_unanswered_question(chosen: ModelServer) -> None:
    """BB-692: each first question of an app came after "[This message got no answer.]"."""
    configure(chosen, KIND, MODEL)
    rule = {"role": "system", "content": "Always answer in French."}
    question = {"role": "user", "content": "Is it raining?"}
    with run_gateway() as gateway:
        sent = gateway.http.post("/v1/chat/completions", json={"messages": [rule, question]})
        assert sent.status_code == 200, sent.text
        first = _last_conversation(chosen)
        answer = {"role": "assistant", "content": chosen.answer}
        gateway.http.post(
            "/v1/chat/completions",
            json={"messages": [rule, question, answer, {**question, "content": "And now?"}]},
        )

    assert "got no answer" not in str(first)
    assert [message["role"] for message in first] == ["user", "assistant", "user"]
    assert _last_conversation(chosen)[:3] == first


def test_an_app_can_send_a_document_before_the_question(chosen: ModelServer) -> None:
    configure(chosen, KIND, MODEL)
    texts = ("The rent is 900 euros.", "What is the rent?")
    with run_gateway() as gateway:
        messages = [{"role": "user", "content": text} for text in texts]
        gateway.http.post("/v1/chat/completions", json={"messages": messages})

    (message,) = _last_conversation(chosen)
    assert all(text in str(message["content"]) for text in texts)


def _last_conversation(server: ModelServer) -> list[dict[str, Any]]:
    """Return the messages of the last chat request, without the system prompt."""
    [*_, body] = [request["body"] for request in server.requests if request["stream"]]
    return [message for message in json.loads(body)["messages"] if message["role"] != "system"]


def _roles_of_last_request(server: ModelServer) -> list[str]:
    """Return who wrote each message of the last chat request, without the system prompt."""
    return [message["role"] for message in _last_conversation(server)]
