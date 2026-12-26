"""A model may write what Hachi writes when it ends a turn itself (BB-655)."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.agent import TurnOutcome, read_ending
from hachi.core.llm import ToolCall
from hachi.gateway.orchestrator import AgentSession
from tests.integration.gateway_restarts import run_gateway
from tests.integration.model_server import ModelServer, configure

Boot = Callable[..., AgentSession]

pytestmark = pytest.mark.usefixtures("decoy")

ANSWERS = [
    "[DECLINED] Team sync, Friday 3 pm",
    "[CANCELLED] Team lunch on Monday",
    "[INCOMPLETE] is the label of the task.",
    "\\[DECLINED] is how you write it in Markdown.",
    "Your log ends like this:\n\n[Response incomplete: the connection broke.]",
    "It says:\n\n[Response truncated: the conversation filled the model's context window. "
    "Go on in a new chat.]",
]


@pytest.fixture(params=ANSWERS, ids=["declined", "cancelled", "steps", "escaped", "log", "window"])
def answering(request: pytest.FixtureRequest, chosen: ModelServer) -> ModelServer:
    configure(chosen, "openai-compatible", "own-model")
    chosen.answer = request.param
    return chosen


def test_it_is_an_answer_like_any_other(answering: ModelServer, boot: Boot) -> None:
    session = boot()

    ending = read_ending(session.chat("Write the subject line."))
    session.chat("Make it friendlier.")

    assert (ending.outcome, ending.text) == (TurnOutcome.FINISHED, answering.answer)
    assert "Write the subject line." in _newest_messages(answering)
    assert answering.answer in _newest_messages(answering)


def test_a_reopened_conversation_still_has_it(answering: ModelServer, boot: Boot) -> None:
    session = boot()
    session.chat("Write the subject line.")
    session.shutdown()

    boot(session._session_id).chat("Make it friendlier.")

    assert "Write the subject line." in _newest_messages(answering)
    assert answering.answer in _newest_messages(answering)


def test_a_one_off_task_prints_it_and_succeeds(answering: ModelServer) -> None:
    result = CliRunner().invoke(app, ["run", "Write the subject line."])

    assert (result.exit_code, result.stdout.strip()) == (0, answering.answer)


@pytest.mark.parametrize("stream", [False, True])
def test_a_client_of_the_openai_api_gets_it(answering: ModelServer, stream: bool) -> None:
    body = {"messages": [{"role": "user", "content": "Write the subject line."}]}
    with run_gateway() as gateway:
        response = gateway.http.post("/v1/chat/completions", json={**body, "stream": stream})

    assert response.status_code == 200
    assert _text_of(response.text, stream) == answering.answer


def test_a_sub_agent_reports_it_as_its_result(answering: ModelServer, boot: Boot) -> None:
    task = {"role": "researcher", "task": "Write the subject line."}
    call = ToolCall(id="t1", name="delegate_task", input=task)

    report = str(boot().loop.registry.execute(call))

    assert "Status: success" in report
    assert f"Result: {answering.answer}" in report


def _newest_messages(server: ModelServer) -> list[str]:
    [*_, newest] = [request["body"] for request in server.requests if request["stream"]]
    return [str(message.get("content")) for message in json.loads(newest)["messages"]]


def _text_of(response: str, stream: bool) -> str:
    if not stream:
        return str(json.loads(response)["choices"][0]["message"]["content"])
    chunks = [line.removeprefix("data: ") for line in response.split("\n\n") if "{" in line]
    deltas = [choice["delta"] for chunk in chunks for choice in json.loads(chunk)["choices"]]
    return "".join(delta.get("content") or "" for delta in deltas)
