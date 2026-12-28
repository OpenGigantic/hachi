"""Stop ends a turn while the model's server says nothing (BB-375).

The server on this machine answers nothing until the test ends, or stays silent after it
opened its answer or sent some text. Each wait would last a minute or longer.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import (
    AnthropicClient,
    BaseLLMClient,
    LLMResponse,
    Message,
    OpenAICompatibleClient,
    ToolCall,
)
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy

# Far longer than a Stop takes, and shorter than any wait for the model.
PATIENCE = 15.0


class _SilentServer(ThreadingHTTPServer):
    """Sends ``sent`` in answer to each request, and nothing more before ``ended`` is set."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.asked = threading.Event()
        self.ended = threading.Event()
        self.requests = 0
        self.sent: str | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class _Handler(BaseHTTPRequestHandler):
    server: _SilentServer

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.requests += 1
        if self.server.sent is not None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(self.server.sent.encode())
            self.wfile.flush()
        self.server.asked.set()
        self.server.ended.wait()

    def log_message(self, format: str, *args: object) -> None:
        """Keep the server quiet."""


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_SilentServer]:
    silent_server = _SilentServer()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", silent_server.url)
    thread = threading.Thread(target=silent_server.serve_forever)
    thread.start()
    yield silent_server
    silent_server.ended.set()
    silent_server.shutdown()
    thread.join()
    silent_server.server_close()


def _openai(server: _SilentServer) -> BaseLLMClient:
    return OpenAICompatibleClient(f"{server.url}/v1", "gpt-4o", api_key="k")


def _anthropic(_server: _SilentServer) -> BaseLLMClient:
    return AnthropicClient(api_key="k")


def _reply_after_stop(
    client: BaseLLMClient, may_stop: threading.Event, registry: ToolRegistry | None = None
) -> str:
    """Run a turn, stop it once *may_stop* is set, and return its reply."""
    replies: list[str] = []

    def _on_event(name: str, _payload: dict[str, Any]) -> None:
        if name == "text_delta":
            may_stop.set()

    loop = ExecutionLoop(client, registry or ToolRegistry(), SubAgentMemory(), on_event=_on_event)
    loop.add_user_message("do it")
    turn = threading.Thread(target=lambda: replies.append(loop.run()), daemon=True)
    turn.start()
    assert may_stop.wait(PATIENCE)
    loop.cancel()
    turn.join(PATIENCE)
    assert not turn.is_alive(), "the turn went on after Stop"
    loop.shutdown(wait=False)
    return replies[0]


@pytest.mark.parametrize("sent", [None, ""], ids=["no-answer", "answer-opened"])
@pytest.mark.parametrize("build", [_openai, _anthropic], ids=["openai-compatible", "anthropic"])
def test_stop_ends_a_silent_wait(
    server: _SilentServer, build: Callable[[_SilentServer], BaseLLMClient], sent: str | None
) -> None:
    """BB-375: Stop waited for the server, up to a minute, or ten once the answer was open."""
    server.sent = sent

    assert _reply_after_stop(build(server), server.asked) == "[CANCELLED]"
    assert server.requests == 1


def test_stop_keeps_the_text_that_had_arrived(server: _SilentServer) -> None:
    server.sent = f"data: {json.dumps({'choices': [{'delta': {'content': 'first half'}}]})}\n\n"

    assert _reply_after_stop(_openai(server), threading.Event()) == "[CANCELLED] first half"


def test_stop_ends_a_wait_behind_a_proxy(
    server: _SilentServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A proxy from the environment has a connection pool of its own."""
    monkeypatch.setenv("HTTP_PROXY", server.url)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    client = OpenAICompatibleClient("http://model.test/v1", "gpt-4o", api_key="k")

    assert _reply_after_stop(client, server.asked) == "[CANCELLED]"


def test_stop_is_no_failure_of_the_provider(server: _SilentServer) -> None:
    """Otherwise Stop would ask the next provider, and in time close this one's circuit."""
    policy = RetryPolicy()
    recorder = HealthRecorder("primary", policy)
    fallback = (_openai(server), HealthRecorder("fallback", policy))
    client = ResilientClient(_openai(server), policy, recorder, [fallback])

    assert _reply_after_stop(client, server.asked) == "[CANCELLED]"
    assert server.requests == 1
    assert recorder.snapshot().consecutive_failures == 0


class _FailsAtOnce(BaseLLMClient):
    """A model whose server refuses every connection."""

    model = "gpt-4o"

    def __init__(self) -> None:
        self.calls = 0
        self.failed = threading.Event()

    def generate(self, *_args: Any, **_kwargs: Any) -> LLMResponse:
        self.calls += 1
        self.failed.set()
        raise ConnectionError("connection refused")

    def list_models(self) -> list[str]:
        return []


def test_stop_during_the_pause_before_a_retry_ends_the_turn() -> None:
    client = _FailsAtOnce()

    assert _reply_after_stop(client, client.failed) == "[CANCELLED]"
    assert client.calls == 1


class _CallsOneTool(BaseLLMClient):
    """A model that asks for the ``ask_model`` tool."""

    model = "gpt-4o"

    def generate(self, *_args: Any, **_kwargs: Any) -> LLMResponse:
        return LLMResponse(tool_calls=[ToolCall(id="c1", name="ask_model", input={})])

    def list_models(self) -> list[str]:
        return []


def test_stop_also_ends_the_model_call_of_a_tool(server: _SilentServer) -> None:
    """BB-375: a sub-agent that waited for its model kept waiting, and then went on."""
    ended = threading.Event()

    def _ask_model() -> str:
        try:
            return _openai(server).generate([Message(role="user", content="hi")]).content or ""
        finally:
            ended.set()

    registry = ToolRegistry()
    schema = {"name": "ask_model", "input_schema": {"type": "object", "properties": {}}}
    registry.register(schema, _ask_model)

    assert _reply_after_stop(_CallsOneTool(), server.asked, registry) == "[CANCELLED]"
    assert ended.wait(PATIENCE), "the tool's model call went on after Stop"
