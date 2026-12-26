"""A booted session sends no request to its model once a spending cap would be crossed (BB-1348).

The session reads a real ``settings.toml`` and talks to a model server on this machine,
which counts the requests that reach it.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.llm import today_utc_str
from hachi.core.sessions import SessionStore
from hachi.gateway.orchestrator import AgentSession, boot_agent

REFUSED = "[BUDGET LIMIT REACHED]"
USAGE = {"prompt_tokens": 10_000, "completion_tokens": 8_000}  # $0.105 on gpt-4o
ANSWER = {"content": "the answer"}
TOOL_CALL = {
    "tool_calls": [
        {"index": 0, "id": "c1", "function": {"name": "list_roles", "arguments": "{}"}},
    ]
}


class _ModelServer(ThreadingHTTPServer):
    """Counts chat requests and streams the same reply to each."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _ModelHandler)
        self.requests: list[dict[str, Any]] = []
        self.reply: dict[str, Any] = ANSWER


class _ModelHandler(BaseHTTPRequestHandler):
    server: _ModelServer

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(body)
        chunks = [
            {"choices": [{"delta": self.server.reply, "finish_reason": "stop"}]},
            {"choices": [], "usage": USAGE},
        ]
        if body.get("stream"):
            text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        else:
            text = json.dumps({"choices": [{"message": {"content": "A title"}}], "usage": USAGE})
        self.send_response(200)
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self, format: str, *args: Any) -> None:
        """Keep the server quiet."""


@pytest.fixture
def server() -> Iterator[_ModelServer]:
    model_server = _ModelServer()
    thread = threading.Thread(target=model_server.serve_forever)
    thread.start()
    yield model_server
    model_server.shutdown()
    thread.join()
    model_server.server_close()


@pytest.fixture
def boot(
    isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch, server: _ModelServer
) -> Iterator[Callable[[str], AgentSession]]:
    """Return a function that boots a session with the given ``[limits]`` line."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    sessions: list[AgentSession] = []

    def _boot(limit: str) -> AgentSession:
        settings.write_text(
            '[provider]\nkind = "openai-compatible"\nmodel = "gpt-4o"\n'
            f'base_url = "http://127.0.0.1:{server.server_port}/v1"\n'
            'api_key_env = "OPENAI_API_KEY"\n'
            f'[memory]\nbackend = "in_memory"\n[limits]\n{limit}\n',
            encoding="utf-8",
        )
        sessions.append(boot_agent())
        return sessions[-1]

    yield _boot
    for session in sessions:
        session.shutdown()


@pytest.mark.parametrize(
    "setting", ["max_daily_cost_usd", "max_session_cost_usd", "max_turn_cost_usd"]
)
def test_a_session_sends_nothing_when_its_first_call_could_cross_a_dollar_cap(
    boot: Callable[[str], AgentSession], server: _ModelServer, setting: str
) -> None:
    """BB-1348: the call was sent, and the reply came back with no warning."""
    session = boot(f"{setting} = 0.01")

    reply = session.chat("What is on my calendar today?")

    assert reply.startswith(REFUSED)
    assert f"limits.{setting}" in reply
    session.shutdown()  # runs the jobs the turn queued
    assert server.requests == []


def test_the_daily_cap_counts_what_this_turn_has_spent_so_far(
    boot: Callable[[str], AgentSession], server: _ModelServer
) -> None:
    """BB-1348: the daily total was read only between turns, so one turn could pass the cap."""
    server.reply = TOOL_CALL
    session = boot("max_daily_cost_usd = 0.30")

    reply = session.chat("Which roles exist?")

    assert reply.startswith(REFUSED)
    assert "daily cost cap" in reply
    assert len(server.requests) == 2  # $0.21 spent; a third call could pass $0.30


def test_the_daily_cap_counts_what_other_sessions_spent_today(
    boot: Callable[[str], AgentSession], server: _ModelServer
) -> None:
    session = boot("max_daily_cost_usd = 0.30")
    store = SessionStore()
    store.record_daily_cost(today_utc_str(), 0.29)
    store.shutdown()

    assert session.chat("Which roles exist?").startswith(REFUSED)
    assert server.requests == []
