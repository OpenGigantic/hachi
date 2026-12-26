"""Hachi and the context length that Ollama gives a model."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from hachi.core.llm import Message, ProviderReplyError, create_llm_client
from hachi.core.memory import MemoryManager

_REQUEST = [Message(role="user", content="word " * 5_000)]  # About 6,250 tokens.


class _Ollama(ThreadingHTTPServer):
    """Answers like Ollama, and keeps the path of each request.

    Attributes:
        context_length: What it gives a model, or None for a version that doesn't report it.
        model_limit: The most that the model accepts.
        is_loaded: Whether the model is in memory. Loading it or a chat puts it there.
        is_failing: Whether it answers each request with an error, as while it starts.
    """

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.context_length: int | None = 4_096
        self.model_limit = 262_144
        self.is_loaded = True
        self.is_failing = False
        self.paths: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    server: _Ollama

    def do_GET(self) -> None:
        self.server.paths.append(self.path)
        if self.server.is_failing:
            self.send_error(503)
            return
        model: dict[str, Any] = {"name": "qwen3:latest"}
        if self.server.context_length is not None:
            model["context_length"] = self.server.context_length
        self._send({"models": [model] if self.server.is_loaded else []})

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.paths.append(self.path)
        if self.path == "/api/show":
            self._send({"model_info": {"qwen3.context_length": self.server.model_limit}})
            return
        self.server.is_loaded = True
        self._send({"choices": [{"message": {"content": "Hi."}, "finish_reason": "stop"}]})

    def _send(self, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 (the base class's name)
        """Keep the test output clean."""


@pytest.fixture
def ollama() -> Iterator[_Ollama]:
    server = _Ollama()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _client(server: _Ollama):
    base_url = f"http://127.0.0.1:{server.server_port}/v1"
    return create_llm_client({"kind": "ollama", "model": "qwen3", "base_url": base_url})


def test_a_request_that_ollama_would_cut_is_not_sent(ollama: _Ollama) -> None:
    """BB-476: Ollama cuts it in silence, and the model answers half a question."""
    with pytest.raises(ProviderReplyError) as refused:
        _client(ollama).generate(_REQUEST)

    assert "/v1/chat/completions" not in ollama.paths
    assert "qwen3" in refused.value.detail
    assert "4,096 tokens" in refused.value.detail
    assert "OLLAMA_CONTEXT_LENGTH=32768" in refused.value.detail
    assert refused.value.transient is False


def test_a_picture_takes_the_room_of_a_picture_and_not_of_its_encoding(ollama: _Ollama) -> None:
    """BB-789: a photo of 300 KB counted as 100,000 tokens, so it was never sent."""
    url = f"data:image/jpeg;base64,{'A' * 400_000}"
    photo = Message(role="user", content=[{"type": "image_url", "image_url": {"url": url}}])

    assert _client(ollama).generate([photo]).content == "Hi."
    with pytest.raises(ProviderReplyError, match="4,096 tokens"):
        _client(ollama).generate([photo, photo, photo])


def test_the_next_message_goes_through_once_ollama_gives_more(ollama: _Ollama) -> None:
    client = _client(ollama)
    with pytest.raises(ProviderReplyError):
        client.generate(_REQUEST)

    ollama.context_length = 32_768

    assert client.generate(_REQUEST).content == "Hi."


def test_a_model_that_is_not_loaded_is_loaded_first(ollama: _Ollama) -> None:
    ollama.is_loaded = False

    with pytest.raises(ProviderReplyError):
        _client(ollama).generate(_REQUEST)

    assert ollama.paths[:3] == ["/api/ps", "/api/generate", "/api/ps"]


def test_a_model_with_a_short_context_is_named_as_the_reason(ollama: _Ollama) -> None:
    ollama.model_limit = 4_096

    with pytest.raises(ProviderReplyError, match="Choose a model with a longer context"):
        _client(ollama).generate(_REQUEST)


def test_the_length_is_read_once(ollama: _Ollama) -> None:
    ollama.context_length = 32_768
    client = _client(ollama)

    client.generate(_REQUEST)
    client.generate(_REQUEST)

    assert ollama.paths.count("/api/ps") == 1


def test_a_version_that_reports_no_length_still_answers(ollama: _Ollama) -> None:
    ollama.context_length = None

    assert _client(ollama).generate(_REQUEST).content == "Hi."


def test_the_history_takes_half_of_what_ollama_gives(ollama: _Ollama) -> None:
    ollama.context_length = 16_384
    memory = MemoryManager(context_window=_client(ollama).context_window)

    assert ollama.paths == []  # Loading a model takes time, so a session starts without it.
    memory.prepare_for_turn()

    assert memory.scale_to_budget(24_000) == 8_192


def test_a_server_that_is_off_leaves_the_usual_history(ollama: _Ollama) -> None:
    client = _client(ollama)
    ollama.shutdown()
    ollama.server_close()
    memory = MemoryManager(context_window=client.context_window)

    memory.prepare_for_turn()

    assert memory.scale_to_budget(24_000) == 24_000


def _long_conversation() -> list[Message]:
    return [
        message
        for number in range(40)
        for message in (
            Message(role="user", content=f"question {number} " + "and so on " * 100),
            Message(role="assistant", content=f"Answer {number}"),
        )
    ]


def test_a_saved_conversation_comes_back_without_loading_the_model(ollama: _Ollama) -> None:
    """BB-715: saving a setting starts the agents of all open chats again."""
    ollama.context_length = 16_384
    ollama.is_loaded = False
    memory = MemoryManager(context_window=_client(ollama).context_window)

    memory.restore_conversation(_long_conversation())
    assert ollama.paths == []

    memory.add_message(Message(role="user", content="Please go on"))

    assert "/api/generate" in ollama.paths
    assert memory.estimate_token_count() <= 8_192
    assert [m.content for m in memory.history][-2:] == ["Answer 39", "Please go on"]


def test_a_server_that_does_not_answer_yet_is_asked_again(ollama: _Ollama) -> None:
    ollama.context_length = 16_384
    ollama.is_failing = True
    memory = MemoryManager(context_window=_client(ollama).context_window)
    memory.restore_conversation(_long_conversation())
    memory.add_message(Message(role="user", content="Hello?"))
    memory.prepare_for_turn()
    assert memory.scale_to_budget(24_000) == 24_000

    ollama.is_failing = False
    memory.prepare_for_turn()

    assert memory.scale_to_budget(24_000) == 8_192
    assert memory.estimate_token_count() <= 8_192
