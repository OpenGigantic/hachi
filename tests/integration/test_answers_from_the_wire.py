"""What Hachi does with an answer of a model's server that isn't a plain reply."""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.agent import TurnOutcome, read_ending
from hachi.core.config import ProviderSettings, get_hachi_paths
from hachi.core.llm import (
    LLMResponse,
    Message,
    OpenAICompatibleClient,
    ProviderReplyError,
    create_llm_client,
)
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


def _event(data: dict[str, object]) -> bytes:
    return f"event: {data.get('type', 'message')}\ndata: {json.dumps(data)}\n\n".encode()


STREAMED_ECHO = _event({"type": "error", "error": {"type": "e", "message": f"Key {OWN_KEY}"}})
MIDDLE = STREAMED_ECHO.index(OWN_KEY.encode()) + 5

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
    "parts": (200, EVENTS, [STREAMED_ECHO[:MIDDLE], STREAMED_ECHO[MIDDLE:]]),
    "compressed": (200, {**EVENTS, "Content-Encoding": "gzip"}, [gzip.compress(STREAMED_ECHO)]),
    "escaped": (401, JSON, json.dumps({"error": f"Key {OWN_KEY}"}).replace("-", "\\u002D")),
}


@pytest.mark.usefixtures("kind")
@pytest.mark.parametrize("echo", ECHOES.values(), ids=ECHOES.keys())
def test_a_key_in_the_servers_error_is_not_shown(
    chosen: ModelServer,
    echo: tuple[int, dict[str, str], str | list[bytes]],
    caplog: pytest.LogCaptureFixture,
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


def test_a_key_in_an_error_after_some_text_is_not_saved(chosen: ModelServer, boot: Boot) -> None:
    configure(chosen, "openai-compatible", "own-model")
    begin = _event({"choices": [{"delta": {"content": "Hello"}, "finish_reason": None}]})
    chosen.raw = (200, EVENTS, [begin + STREAMED_ECHO[:MIDDLE], STREAMED_ECHO[MIDDLE:]])
    session = boot()

    answer = session.chat("Hello")
    session.shutdown()

    assert answer.startswith("Hello")
    assert "Key ***" in answer
    files = [path for path in get_hachi_paths().sessions_db.parent.rglob("*") if path.is_file()]
    assert [path.name for path in files if OWN_KEY.encode() in path.read_bytes()] == []


def test_a_key_in_an_error_without_a_stream_is_not_shown(chosen: ModelServer) -> None:
    """The slash is escaped, as PHP does it."""
    message = json.dumps({"error": {"message": "Key a/key/of/ours"}}).replace("/", "\\/")
    chosen.raw = (200, JSON, message)
    client = OpenAICompatibleClient(f"{chosen.url}/v1", "m", api_key="a/key/of/ours")

    with pytest.raises(ProviderReplyError, match=r"Key \*\*\*"):
        client.generate([Message(role="user", content="Hello")])


def test_a_key_in_an_answer_stays(chosen: ModelServer) -> None:
    """The user can ask for a file with the key in it."""
    choice = {"message": {"content": f"KEY={OWN_KEY}"}, "finish_reason": "stop"}
    chosen.raw = (200, JSON, json.dumps({"error": None, "choices": [choice]}))
    client = OpenAICompatibleClient(f"{chosen.url}/v1", "m", api_key=OWN_KEY)
    question = [Message(role="user", content="Hello")]

    whole = client.generate(question)
    delta = _event({"error": None, "choices": [{**choice, "delta": choice["message"]}]})
    chosen.raw = (200, EVENTS, [delta])
    _text, streamed = drain_stream(client.generate_stream(question))

    assert whole.content == streamed.content == f"KEY={OWN_KEY}"


@pytest.mark.parametrize("character", ["\u2028", "\u2029", "\x85"])
def test_a_character_that_can_end_a_line_loses_no_text(
    chosen: ModelServer, boot: Boot, character: str
) -> None:
    """A part of the answer that has one, which JSON allows, was missing without a word."""
    configure(chosen, "openai-compatible", "own-model")
    texts = ["Rent is due on the 1st.", f"{character}Do NOT pay ", "twice."]
    parts = [{"choices": [{"delta": {"content": text}}]} for text in texts]
    parts.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
    body = "".join(f"data: {json.dumps(part, ensure_ascii=False)}\n\n" for part in parts)
    chosen.raw = (200, EVENTS, body)

    assert boot().chat("Hello") == "".join(texts)


def _stream_calls(
    chosen: ModelServer, *fragments: dict[str, object], ends: str | None
) -> LLMResponse:
    """Answer with *fragments* of tool calls, one in each part, and read the answer."""
    parts = [{"choices": [{"delta": {"tool_calls": [fragment]}}]} for fragment in fragments]
    last = {"choices": [{"delta": None, "finish_reason": ends}]}
    chosen.raw = (200, EVENTS, [*(_event(part) for part in [*parts, last]), b"data: [DONE]\n\n"])
    client = OpenAICompatibleClient(f"{chosen.url}/v1", "m", api_key="k")
    return drain_stream(client.generate_stream([Message(role="user", content="Hello")]))[1]


@pytest.mark.parametrize("ends", ["tool_calls", "tool_use", "eos"])
@pytest.mark.parametrize("arguments", ["", None, "null", {}], ids=repr)
def test_a_tool_that_takes_no_arguments_runs_without_them(
    chosen: ModelServer, arguments: object, ends: str
) -> None:
    """Some servers leave them out, and the call was refused as one that was cut off."""
    function = {"name": "list_roles", "arguments": arguments}
    call = {"index": 0, "id": "c1", "function": function}

    [streamed] = _stream_calls(chosen, call, ends=ends).tool_calls
    message = {"content": None, "tool_calls": [call]}
    whole = {"choices": [{"message": message, "finish_reason": ends}]}
    chosen.raw = (200, JSON, json.dumps(whole))
    client = OpenAICompatibleClient(f"{chosen.url}/v1", "m", api_key="k")
    [plain] = client.generate([Message(role="user", content="Hello")]).tool_calls

    assert (streamed.input, streamed.parse_error) == ({}, None)
    assert (plain.input, plain.parse_error) == ({}, None)


@pytest.mark.parametrize("ends", ["length", "max_tokens", "insufficient_system_resource", None])
def test_a_tool_call_that_was_cut_off_before_its_arguments_is_marked(
    chosen: ModelServer, ends: str | None
) -> None:
    call = {"index": 0, "id": "c1", "function": {"name": "write_file", "arguments": ""}}

    [cut_off] = _stream_calls(chosen, call, ends=ends).tool_calls

    assert cut_off.parse_error


@pytest.mark.parametrize("index", [{}, {"index": 0}], ids=["no index", "same index"])
def test_two_tool_calls_without_a_number_of_their_own_stay_two(
    chosen: ModelServer, index: dict[str, int]
) -> None:
    """They became one call with the arguments of both, which no tool could run."""
    fragments = [
        {**index, "id": "c1", "function": {"name": "read_file", "arguments": '{"path": '}},
        {**index, "function": {"arguments": '"a.txt"}'}},
        {**index, "id": "c2", "function": {"name": "list_files", "arguments": '{"path": "b"}'}},
    ]

    calls = _stream_calls(chosen, *fragments, ends="tool_calls").tool_calls

    assert [(call.id, call.name, call.input) for call in calls] == [
        ("c1", "read_file", {"path": "a.txt"}),
        ("c2", "list_files", {"path": "b"}),
    ]


@pytest.mark.parametrize("index", [{}, {"index": 0}], ids=["no index", "same index"])
def test_two_tool_calls_without_an_id_stay_two(chosen: ModelServer, index: dict[str, int]) -> None:
    """A server may repeat the name with each piece of the arguments, so the name isn't enough."""
    fragments = [
        {**index, "function": {"name": "read_file", "arguments": '{"path": '}},
        {**index, "function": {"name": "read_file", "arguments": '"a.txt"}'}},
        {**index, "function": {"name": "read_file", "arguments": '{"path": "b.txt"}'}},
    ]

    calls = _stream_calls(chosen, *fragments, ends="tool_calls").tool_calls

    assert [call.input for call in calls] == [{"path": "a.txt"}, {"path": "b.txt"}]


@pytest.mark.parametrize(
    "fragments",
    [
        [
            {"id": "c1", "function": {"name": "read_file", "arguments": '{"path": '}},
            {"id": "c2", "function": {"name": "read_file", "arguments": '"a.txt"}'}},
        ],
        [
            {"id": "c1", "function": {"arguments": ""}},
            {"function": {"name": "read_file"}},
            {"function": {"arguments": '{"path": "a.txt"}'}},
        ],
    ],
    ids=["a new id for each piece", "the name after the id"],
)
def test_one_tool_call_in_odd_pieces_stays_one(
    chosen: ModelServer, fragments: list[dict[str, object]]
) -> None:
    [call] = _stream_calls(chosen, *fragments, ends="tool_calls").tool_calls

    assert (call.name, call.input) == ("read_file", {"path": "a.txt"})


def test_a_broken_tool_call_does_not_spoil_the_next_one(chosen: ModelServer) -> None:
    fragments = [
        {"index": 0, "id": "c1", "function": {"name": "read_file", "arguments": '{"path": '}},
        {"index": 0, "id": "c2", "function": {"name": "list_files", "arguments": '{"path": "b"}'}},
    ]

    broken, whole = _stream_calls(chosen, *fragments, ends="tool_calls").tool_calls

    assert broken.parse_error
    assert (whole.name, whole.input, whole.parse_error) == ("list_files", {"path": "b"}, None)


@pytest.mark.parametrize("first", [None, "", '{"path": "a.txt"}'])
@pytest.mark.parametrize("second", [None, ""])
def test_a_tool_without_arguments_does_not_get_those_of_another_one(
    chosen: ModelServer, first: str | None, second: str | None
) -> None:
    """Some servers send neither a number, nor an id, nor arguments for it."""
    fragments = [
        {"function": {"name": "read_file", "arguments": first}},
        {"function": {"name": "list_roles", "arguments": second}},
    ]

    calls = _stream_calls(chosen, *fragments, ends="tool_calls").tool_calls

    assert [(call.name, call.input) for call in calls] == [
        ("read_file", {"path": "a.txt"} if first else {}),
        ("list_roles", {}),
    ]


def test_a_stream_that_ends_after_its_comments_was_broken_off(
    chosen: ModelServer, boot: Boot
) -> None:
    """A server sends them while it waits for the model. It was called an empty reply."""
    configure(chosen, "openai-compatible", "own-model")
    chosen.raw = (200, EVENTS, [b": waiting\n\n", b": waiting\n\n"])

    with pytest.raises(ProviderReplyError, match="closed the connection"):
        boot().chat("Hello")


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
