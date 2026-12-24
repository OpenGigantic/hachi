"""What an OpenAI client sees when its request has no whole answer (BB-414, BB-415).

The gateway, the runtime, and the agents are real; the model on this machine follows a
script, which can fail, stop halfway, or keep the turn waiting.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.core.config import get_hachi_paths
from tests.integration.gateway_restarts import (
    TOKEN,
    Gateway,
    Model,
    World,
    run_gateway,
    set_tier,
)

_BOTH_MODES = pytest.mark.parametrize("stream", [False, True], ids=["whole", "streamed"])
_PATIENCE = 20.0


@dataclass(frozen=True)
class _Step:
    """One reply of the model: an error, or text and maybe a tool call."""

    text: str = ""
    call: dict[str, Any] | None = None
    finish: str = "stop"
    status: int = 200
    holds: bool = False  # Send the text, and then nothing until the test ends.
    retry_after: str = ""


@dataclass
class _Script:
    """The model's replies, and what the test may wait for."""

    steps: list[_Step] = field(default_factory=list)
    asked: int = 0
    is_waiting: threading.Event = field(default_factory=threading.Event)
    is_ended: threading.Event = field(default_factory=threading.Event)


def _server(script: _Script) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            step = script.steps[min(script.asked, len(script.steps) - 1)]
            script.asked += 1
            self.send_response(step.status)
            if step.retry_after:
                self.send_header("Retry-After", step.retry_after)
            self.end_headers()
            if step.status != 200:
                self.wfile.write(b'{"error": {"message": "credit balance is too low"}}')
                return
            if step.text:
                self._send({"choices": [{"delta": {"content": step.text}}]})
            if step.holds:
                script.is_waiting.set()
                script.is_ended.wait(_PATIENCE * 2)
                return
            delta: dict[str, Any] = {}
            if step.call:
                function = {**step.call, "arguments": json.dumps(step.call["arguments"])}
                delta = {"tool_calls": [{"index": 0, "id": "call-1", "function": function}]}
            self._send({"choices": [{"delta": delta, "finish_reason": step.finish}]})
            self.wfile.write(b"data: [DONE]\n\n")

        def _send(self, chunk: dict[str, Any]) -> None:
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.flush()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            """Keep the test output clean."""

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


@pytest.fixture
def script(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Script]:
    # A hundredth of the usual waits, or a refused call is repeated for a minute (BB-778).
    monkeypatch.setattr("hachi.core.agent._loop._LLM_RETRY_BASE_DELAY", 0.01)
    script = _Script()
    server = _server(script)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    World(Model(), f"http://127.0.0.1:{server.server_address[1]}/v1").set_limits("")
    yield script
    script.is_ended.set()
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def gateway(script: _Script) -> Iterator[Gateway]:
    with run_gateway() as running:
        yield running


def _post(gateway: Gateway, stream: bool, **more: Any) -> httpx.Response:
    body = {"messages": [{"role": "user", "content": "do it"}], "stream": stream, **more}
    return gateway.http.post("/v1/chat/completions", json=body)


def _wait_until(is_true: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + _PATIENCE
    while not is_true():
        assert time.monotonic() < deadline, what
        time.sleep(0.02)


def _write(path: Path) -> dict[str, Any]:
    return {"name": "write_file", "arguments": {"path": str(path), "content": "x"}}


@_BOTH_MODES
def test_a_model_error_before_any_text_is_an_http_error(
    script: _Script, gateway: Gateway, stream: bool
) -> None:
    script.steps = [_Step(status=400)]

    response = _post(gateway, stream)

    assert response.status_code == 400
    error = response.json()["error"]
    assert "credit balance is too low" in error["message"]
    assert error["type"] == "invalid_request_error"
    assert not gateway.plane._connections


def test_a_model_error_after_some_text_ends_the_stream_with_an_error(
    script: _Script, gateway: Gateway, tmp_path: Path
) -> None:
    set_tier("unrestricted")
    script.steps = [_Step("I will write it.", _write(tmp_path / "a.txt")), _Step(status=400)]

    events = _post(gateway, stream=True).text.removesuffix("\n\n").split("\n\n")

    chunks = [json.loads(event.removeprefix("data: ")) for event in events]
    assert [c["choices"][0]["delta"] for c in chunks[:-1]] == [
        {"role": "assistant"},
        {"content": "I will write it."},
    ]
    assert "credit balance is too low" in chunks[-1]["error"]["message"]
    assert not gateway.plane._connections


@_BOTH_MODES
def test_a_client_does_not_repeat_by_itself_what_used_a_tool(
    script: _Script, gateway: Gateway, tmp_path: Path, stream: bool
) -> None:
    set_tier("unrestricted")
    script.steps = [_Step(call=_write(tmp_path / "a.txt")), _Step(status=429)]

    response = _post(gateway, stream)

    assert (tmp_path / "a.txt").exists()
    assert response.status_code == 429
    assert response.headers["x-should-retry"] == "false"


@pytest.mark.parametrize(("status", "retry_after"), [(429, ""), (503, "0.01"), (503, "")])
@_BOTH_MODES
def test_a_client_does_not_repeat_by_itself_a_wait_that_hachi_gave_up(
    script: _Script,
    gateway: Gateway,
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
    status: int,
    retry_after: str,
) -> None:
    """BB-788: an OpenAI client waited for the provider all over again, twice."""
    monkeypatch.setattr("hachi.core.agent._loop._LLM_RETRY_BASE_DELAY", 0.001)
    script.steps = [_Step(status=status, retry_after=retry_after) for _ in range(12)]

    response = _post(gateway, stream)

    assert response.status_code == status
    assert response.headers["x-should-retry"] == "false"


@_BOTH_MODES
def test_a_spending_cap_is_an_error_that_names_the_cap(script: _Script, stream: bool) -> None:
    settings = get_hachi_paths().global_config_toml
    settings.write_text(settings.read_text() + "max_session_tokens = 1\n")
    script.steps = [_Step("hello")]

    with run_gateway() as gateway:
        response = _post(gateway, stream)

    assert response.status_code == 429
    error = response.json()["error"]
    assert error["code"] == error["type"] == "insufficient_quota"
    assert "spending limit" in error["message"]
    assert response.headers["x-should-retry"] == "false"
    assert script.asked == 0


@_BOTH_MODES
def test_an_empty_reply_is_not_an_answer(script: _Script, gateway: Gateway, stream: bool) -> None:
    script.steps = [_Step()]

    response = _post(gateway, stream)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "empty_reply"


@_BOTH_MODES
def test_an_answer_that_the_output_limit_cut_off_says_so(
    script: _Script, gateway: Gateway, stream: bool
) -> None:
    script.steps = [_Step("One, two", finish="length")]

    response = _post(gateway, stream)

    assert response.status_code == 200
    assert "One, two" in response.text
    body = response.text.split("\n\n")[-3].removeprefix("data: ") if stream else response.text
    assert json.loads(body)["choices"][0]["finish_reason"] == "length"


@pytest.mark.parametrize("finish", ["length", "model_context_window_exceeded"])
def test_a_limit_that_left_no_room_for_an_answer_is_named(
    script: _Script, gateway: Gateway, finish: str
) -> None:
    """BB-651: it was the error for an empty reply. OpenAI answers with this finish reason."""
    script.steps = [_Step(finish=finish)]

    response = _post(gateway, stream=False)

    assert response.status_code == 200
    [choice] = response.json()["choices"]
    assert choice["finish_reason"] == "length"


@_BOTH_MODES
def test_a_declined_request_is_an_error_not_to_repeat(
    script: _Script, gateway: Gateway, stream: bool
) -> None:
    """BB-650: half an answer, or an empty reply to send again."""
    script.steps = [_Step(finish="content_filter")]

    response = _post(gateway, stream)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "content_filter"
    assert response.headers["x-should-retry"] == "false"
    assert script.asked == 1


@pytest.mark.parametrize(
    ("stream", "text"),
    [(False, ""), (True, ""), (True, "Working on it.")],
    ids=["whole", "streamed-before-text", "streamed-after-text"],
)
def test_a_hang_up_stops_the_turn_and_frees_its_session(
    script: _Script, gateway: Gateway, tmp_path: Path, stream: bool, text: str
) -> None:
    set_tier("unrestricted")
    script.steps = [_Step(text, holds=True), _Step(call=_write(tmp_path / "a.txt")), _Step("Done")]
    body = json.dumps({"messages": [{"role": "user", "content": "do it"}], "stream": stream})
    url = gateway.http.base_url
    with socket.create_connection((url.host, url.port or 0)) as client:
        head = [
            "POST /v1/chat/completions HTTP/1.1",
            "Host: gateway",
            f"Authorization: Bearer {TOKEN}",
            "Content-Type: application/json",
            f"Content-Length: {len(body)}",
        ]
        client.sendall(("\r\n".join(head) + "\r\n\r\n" + body).encode())
        assert script.is_waiting.wait(_PATIENCE)
        if text:
            client.settimeout(_PATIENCE)
            received = b""
            while text.encode() not in received:
                received += client.recv(4096)
        assert len(gateway.plane._connections) == 1

    left_at = time.monotonic()
    _wait_until(lambda: not gateway.plane._connections, "the turn went on after the hang-up")

    assert time.monotonic() - left_at < 5
    assert script.asked == 1
    assert not (tmp_path / "a.txt").exists()


def test_errors_before_a_turn_have_the_format_of_openai(script: _Script, gateway: Gateway) -> None:
    url = "/v1/chat/completions"
    no_token = gateway.http.post(url, json={}, headers={"Authorization": "Bearer nope"})
    malformed = gateway.http.post(url, json={"messages": "hello"})
    empty = gateway.http.post(url, json={"messages": []})

    assert (no_token.status_code, no_token.json()["error"]["type"]) == (401, "authentication_error")
    assert (malformed.status_code, malformed.json()["error"]["param"]) == (422, "messages")
    assert (empty.status_code, empty.json()["error"]["message"]) == (400, "no user message content")


def test_a_full_gateway_answers_with_an_error_to_retry(
    script: _Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "1")
    script.steps = [_Step("hello", holds=True)]
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        clients.submit(gateway.post, gateway.open_session(), "a long one")
        assert script.is_waiting.wait(_PATIENCE)
        response = _post(gateway, stream=True)
        script.is_ended.set()

    assert (response.status_code, response.json()["error"]["code"]) == (503, "too_many_sessions")
    assert "x-should-retry" not in response.headers


@_BOTH_MODES
def test_what_needs_approval_is_refused_at_once(
    script: _Script, tmp_path: Path, stream: bool
) -> None:
    """Nobody can approve an action for an API client, so its turn doesn't wait for anyone."""
    outside = tmp_path / "outside" / "note.txt"
    set_tier("guided")
    script.steps = [_Step(call=_write(outside), finish="tool_calls"), _Step(text="I couldn't.")]

    with run_gateway() as gateway:
        started_at = time.monotonic()
        response = _post(gateway, stream)

    assert response.status_code == 200
    assert "I couldn't." in response.text
    assert time.monotonic() - started_at < _PATIENCE
    assert script.asked == 2
    assert not outside.exists()
