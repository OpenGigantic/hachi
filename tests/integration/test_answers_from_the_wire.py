"""What Hachi does with an answer of a model's server that isn't a plain reply."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.agent import TurnOutcome, read_ending
from hachi.core.config import ProviderSettings
from hachi.core.llm import Message, create_llm_client
from hachi.core.llm._client import drain_stream
from hachi.gateway.orchestrator import AgentSession
from tests.integration.gateway_restarts import run_gateway
from tests.integration.model_server import OWN_KEY, ModelServer, configure

Boot = Callable[..., AgentSession]
Start = Callable[[], ModelServer]

pytestmark = pytest.mark.usefixtures("decoy")

EVENTS = {"Content-Type": "text/event-stream"}
JSON = {"Content-Type": "application/json"}


@pytest.fixture(params=["anthropic", "openai-compatible"])
def kind(request: pytest.FixtureRequest, decoy: ModelServer, chosen: ModelServer) -> str:
    configure(chosen, request.param, "own-model")
    return str(request.param)


@pytest.mark.usefixtures("kind")
@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_gets_neither_the_key_nor_the_chat(
    chosen: ModelServer, start_server: Start, status: int
) -> None:
    """BB-656: the Anthropic client followed it, and took the key along."""
    elsewhere = start_server()
    chosen.raw = (status, {"Location": f"{elsewhere.url}/v1/messages"}, "")

    result = CliRunner().invoke(app, ["run", "A private question"])

    assert result.exit_code == 1
    assert elsewhere.requests == []
    assert elsewhere.url in result.stderr
    assert "base_url" in result.stderr


@pytest.mark.usefixtures("kind")
@pytest.mark.parametrize("command", [["models"], ["doctor", "--live"]])
def test_no_check_follows_a_redirect(
    chosen: ModelServer, start_server: Start, command: list[str]
) -> None:
    elsewhere = start_server()
    chosen.raw = (307, {"Location": f"{elsewhere.url}/v1/models"}, "")

    output = " ".join(CliRunner().invoke(app, command).output.split())

    assert elsewhere.requests == []
    assert "Connected to" not in output


ECHOES = {
    "status": (401, JSON, json.dumps({"error": {"message": f"No such key: {OWN_KEY}"}})),
    "page": (500, {"Content-Type": "text/plain"}, f"debug: x-api-key={OWN_KEY}"),
    "stream": (
        200,
        EVENTS,
        "event: error\ndata: "
        + json.dumps({"type": "error", "error": {"type": "e", "message": f"Key {OWN_KEY}"}})
        + "\n\n",
    ),
}


@pytest.mark.usefixtures("kind")
@pytest.mark.parametrize("echo", ECHOES.values(), ids=ECHOES.keys())
def test_a_key_in_the_servers_error_is_not_shown(
    chosen: ModelServer, echo: tuple[int, dict[str, str], str], caplog: pytest.LogCaptureFixture
) -> None:
    """BB-657: only keys in a well-known format were taken out, and only in the web."""
    chosen.raw = echo

    result = CliRunner().invoke(app, ["run", "Hello"])
    with run_gateway() as gateway:
        session = gateway.open_session()
        answer = gateway.post(session, "Hello")

    assert result.exit_code == 1
    assert OWN_KEY in "".join(key for _model, key in chosen.chats)
    assert OWN_KEY not in result.output
    assert "***" in answer.text
    assert OWN_KEY not in answer.text
    assert OWN_KEY not in caplog.text


@pytest.mark.usefixtures("kind")
def test_a_key_that_hachi_did_not_send_is_not_shown_either(chosen: ModelServer) -> None:
    """BB-700: a gateway behind the address can name the key that it uses itself."""
    other_key = "sk-proj-" + "a1B2c3D4" * 6
    error = {"type": "error", "error": {"type": "e", "message": f"Key {other_key}"}}
    chosen.raw = (200, EVENTS, f"event: error\ndata: {json.dumps(error)}\n\n")

    with run_gateway() as gateway:
        answer = gateway.post(gateway.open_session(), "Hello")

    assert answer.status_code >= 400
    assert "Key" in answer.json()["message"]
    assert other_key not in answer.text


@pytest.mark.parametrize("space", ["", " ", "  "])
def test_a_stream_may_leave_out_the_space_after_data(
    chosen: ModelServer, boot: Boot, space: str
) -> None:
    """BB-658: an answer without the space was an empty one that cost nothing."""
    configure(chosen, "openai-compatible", "own-model")
    chunks = [
        {"choices": [{"delta": {"content": "Hello Ada"}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
    ]
    lines = [*map(json.dumps, chunks), "[DONE]"]
    chosen.raw = (200, EVENTS, "".join(f"data:{space}{line}\n\n" for line in lines))

    session = boot()

    assert session.chat("Hello") == "Hello Ada"
    assert session.loop.cost_tracker.snapshot().total_tokens == 7


@pytest.mark.parametrize("reason", ["max_tokens", "model_context_window_exceeded"])
def test_a_tool_call_that_a_limit_cut_off_is_marked(chosen: ModelServer, reason: str) -> None:
    """BB-659: at the end of the context window, a tool ran with half of its arguments."""
    block = {"type": "tool_use", "id": "t1", "name": "run_terminal_command", "input": {}}
    half = {"type": "input_json_delta", "partial_json": '{"command": "ls", "cwd": "/pro'}
    message = {"id": "m", "type": "message", "role": "assistant", "model": "own-model"}
    usage = {"input_tokens": 1, "output_tokens": 1}
    start = {**message, "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}
    delta = {"stop_reason": reason, "stop_sequence": None}
    events = [
        {"type": "message_start", "message": start},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": half},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": delta, "usage": usage},
        {"type": "message_stop"},
    ]
    body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    chosen.raw = (200, EVENTS, body)
    settings = ProviderSettings(
        kind="anthropic", model="own-model", base_url=chosen.url, api_key_env="CHOSEN_KEY"
    )

    client = create_llm_client(settings.model_dump())
    question = Message(role="user", content="List my project.")
    _pieces, response = drain_stream(client.generate_stream([question]))

    [call] = response.tool_calls
    assert "NOT executed" in str(call.parse_error)


def test_an_answer_without_a_single_event_is_explained(chosen: ModelServer) -> None:
    configure(chosen, "anthropic", "own-model")
    chosen.raw = (200, EVENTS, "")

    result = CliRunner().invoke(app, ["run", "Hello"])

    assert result.exit_code == 1
    assert "AssertionError" not in result.stderr
    assert "closed the connection before the reply had ended" in result.stderr


@pytest.mark.usefixtures("kind")
def test_a_wrong_path_is_not_taken_for_an_old_model(chosen: ModelServer) -> None:
    chosen.raw = (404, JSON, '{"detail": "Not Found"}')

    result = CliRunner().invoke(app, ["run", "Hello"])

    assert "base_url" in result.stderr
    assert "remove old models" not in result.stderr


def test_a_provider_that_ran_out_of_resources_did_not_finish(
    chosen: ModelServer, boot: Boot
) -> None:
    configure(chosen, "openai-compatible", "own-model")
    choice = {"delta": {"content": "Half an"}, "finish_reason": "insufficient_system_resource"}
    chosen.raw = (200, EVENTS, f"data: {json.dumps({'choices': [choice]})}\n\ndata: [DONE]\n\n")

    assert read_ending(boot().chat("Hello")).outcome is TurnOutcome.BROKEN_OFF
