"""How long Hachi waits for a model server that goes quiet (BB-1356).

The server on this machine reads each request and then says nothing until the test
ends, or opens its answer and pauses before the first word.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.config import get_hachi_paths
from hachi.core.llm import (
    AnthropicClient,
    BaseLLMClient,
    Capability,
    Message,
    OpenAICompatibleClient,
    ProviderReplyError,
    load_background_client,
)

SHORT = 0.3  # The wait for a first answer in these tests, in seconds.


class _QuietServer(ThreadingHTTPServer):
    """Counts requests, and never finishes one before ``ended`` is set."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.asked = threading.Event()
        self.ended = threading.Event()
        self.requests = 0
        self.pause_after_opening: float | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class _Handler(BaseHTTPRequestHandler):
    server: _QuietServer

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.requests += 1
        self.server.asked.set()
        pause = self.server.pause_after_opening
        if pause is None:
            self.server.ended.wait()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.flush()
        self.server.ended.wait(pause)
        chunk = {"choices": [{"delta": {"content": "thought it over"}, "finish_reason": "stop"}]}
        self.wfile.write(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())

    def log_message(self, format: str, *args: object) -> None:
        """Keep the server quiet."""


@pytest.fixture
def server() -> Iterator[_QuietServer]:
    quiet_server = _QuietServer()
    thread = threading.Thread(target=quiet_server.serve_forever)
    thread.start()
    yield quiet_server
    quiet_server.ended.set()
    quiet_server.shutdown()
    thread.join()
    quiet_server.server_close()


def _loop(client: BaseLLMClient) -> ExecutionLoop:
    loop = ExecutionLoop(client, ToolRegistry(), SubAgentMemory())
    loop.add_user_message("do it")
    return loop


def _openai(server: _QuietServer) -> BaseLLMClient:
    return OpenAICompatibleClient(f"{server.url}/v1", "gpt-4o", api_key="k", timeout=SHORT)


def _anthropic(server: _QuietServer) -> BaseLLMClient:
    return AnthropicClient(api_key="k", timeout=SHORT)


@pytest.mark.parametrize("build", [_openai, _anthropic], ids=["openai-compatible", "anthropic"])
def test_server_that_never_answers_is_asked_once(
    server: _QuietServer,
    monkeypatch: pytest.MonkeyPatch,
    build: Callable[[_QuietServer], BaseLLMClient],
) -> None:
    """BB-1356: each silent wait was repeated, so one turn took three waits or more."""
    monkeypatch.setenv("ANTHROPIC_BASE_URL", server.url)

    with pytest.raises(ProviderReplyError) as caught:
        _loop(build(server)).run()

    assert server.requests == 1
    assert f"{server.url} did not start answering" in str(caught.value)


def test_a_background_call_on_anthropic_waits_less_than_a_turn(
    server: _QuietServer, monkeypatch: pytest.MonkeyPatch, isolated_hachi_home: Path
) -> None:
    """BB-1356: a queued job waited as long as a turn, and held up the jobs behind it."""
    monkeypatch.setenv("ANTHROPIC_BASE_URL", server.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr("hachi.core.llm._background._ANTHROPIC_TIMEOUT_SECONDS", SHORT)
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text('[provider]\nkind = "anthropic"\nmodel = "claude-haiku-5-5"\n')
    client = load_background_client(Capability.SUMMARIZATION)

    with pytest.raises(ProviderReplyError, match=f"within {SHORT:g} seconds"):
        client.generate([Message(role="user", content="hi")])

    assert server.requests == 1


def test_model_that_thinks_longer_than_the_first_wait_is_not_cut_off(
    server: _QuietServer,
) -> None:
    """BB-1356: a long reasoning step after the answer opened counted as no answer."""
    server.pause_after_opening = SHORT * 3

    assert _loop(_openai(server)).run() == "thought it over"


def test_stop_during_a_silent_wait_ends_the_turn_as_stopped(server: _QuietServer) -> None:
    """BB-1356: the turn ignored Stop, asked twice more, and then reported a timeout."""
    loop = _loop(_openai(server))
    replies: list[str] = []
    turn = threading.Thread(target=lambda: replies.append(loop.run()))
    turn.start()
    server.asked.wait()
    loop.cancel()
    turn.join()

    assert replies == ["[CANCELLED]"]
    assert server.requests == 1


def test_run_waits_as_long_as_the_settings_say_and_names_the_server(
    server: _QuietServer, isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1356: ``routing.resilience.timeout_s`` was documented and did nothing."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        f'[provider]\nkind = "openai-compatible"\nmodel = "gpt-4o"\nbase_url = "{server.url}/v1"\n'
        'api_key_env = "OPENAI_API_KEY"\n[memory]\nbackend = "in_memory"\n'
        f"[routing.resilience]\ntimeout_s = {SHORT}\n",
        encoding="utf-8",
    )

    result = CliRunner().invoke(app, ["run", "do it"])

    assert (result.exit_code, result.stdout, server.requests) == (1, "", 1)
    assert server.url in result.stderr
    assert "routing.resilience.timeout_s" in result.stderr
