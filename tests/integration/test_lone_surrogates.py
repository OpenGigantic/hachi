"""BB-1352: a message with a lone surrogate no longer breaks its session.

JSON can escape half of a UTF-16 surrogate pair (``"\\ud800"``), and Python keeps it in
the string, but no such string can be sent as UTF-8. The model request failed, and since
the message stayed in the history, so did every later request in that session.

Each test runs the real gateway server over HTTP with real agent sessions and the real
model client. Only the model is fake: a local OpenAI-compatible server.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.channels.base import InboundMessage
from hachi.channels.router import ChannelRouter
from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.gateway_server import _build_gateway_control_plane
from hachi.core.config import get_hachi_paths
from hachi.core.llm import Message
from hachi.gateway.control_plane import GatewayControlPlane, GatewayHTTPServer
from hachi.gateway.orchestrator import AgentSession

_TOKEN = "surrogate-test-token"
_BROKEN = "bad \ud800 text"
_REPAIRED = "bad \ufffd text"


@dataclass
class _Model:
    """What the fake model received, and the text deltas it answers with."""

    requests: list[list[dict[str, Any]]] = field(default_factory=list)
    deltas: tuple[str, ...] = ("fine",)

    def user_texts(self) -> list[str]:
        """Return the text of each user message in the last request."""
        return [_text(m["content"]) for m in self.requests[-1] if m["role"] == "user"]


def _is_broken(message: Message) -> bool:
    return "\ud800" in _text(message.content)


def _text(content: str | list[dict[str, Any]]) -> str:
    if isinstance(content, str):
        return content
    return " ".join(str(block.get("text", "")) for block in content)


def _model_server(model: _Model) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if body.get("stream"):
                model.requests.append(body["messages"])
                chunks = [{"choices": [{"delta": {"content": text}}]} for text in model.deltas]
                lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
                payload = "".join(lines) + "data: [DONE]\n\n"
            else:
                payload = json.dumps({"choices": [{"message": {"content": "ok"}}]})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(payload.encode())

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            """Keep the test output clean."""

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


@dataclass
class _Gateway:
    """A running gateway, its parts, and the fake model behind it."""

    http: httpx.Client
    model: _Model
    control_plane: GatewayControlPlane
    runtime: _InProcessGatewayRuntime

    def open_session(self) -> str:
        response = self.http.post(
            "/sessions", json={"client_id": "t", "surface": "web", "protocol_version": "1.0"}
        )
        response.raise_for_status()
        return str(response.json()["session_id"])

    def send(self, session_id: str, prompt: str) -> httpx.Response:
        return self.post(f"/sessions/{session_id}/messages", {"prompt": prompt})

    def post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        """POST *body* with every non-ASCII character escaped, as ``json.dumps`` does."""
        headers = {"Content-Type": "application/json"}
        return self.http.post(path, content=json.dumps(body), headers=headers)

    def agent(self, session_id: str) -> AgentSession:
        return self.runtime._agents[session_id]


@pytest.fixture
def gateway(isolated_hachi_home: Path) -> Iterator[_Gateway]:
    model = _Model()
    model_server = _model_server(model)
    model_thread = threading.Thread(target=model_server.serve_forever)
    model_thread.start()
    paths = get_hachi_paths()
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.global_config_toml.write_text(
        '[memory]\nbackend = "fts5_only"\n\n'
        '[provider]\nkind = "openai-compatible"\nmodel = "fake"\n'
        f'base_url = "http://127.0.0.1:{model_server.server_address[1]}/v1"\n',
        encoding="utf-8",
    )
    runtime = _InProcessGatewayRuntime()
    control_plane = _build_gateway_control_plane(runtime=runtime, support=runtime)
    server = GatewayHTTPServer(control_plane, auth_token=_TOKEN)
    base_url = f"http://127.0.0.1:{server.start()}"
    headers = {"Authorization": f"Bearer {_TOKEN}"}
    try:
        with httpx.Client(base_url=base_url, headers=headers, timeout=60) as http:
            yield _Gateway(http, model, control_plane, runtime)
    finally:
        runtime.shutdown()
        server.stop()
        model_server.shutdown()
        model_server.server_close()
        model_thread.join()


def test_a_message_with_a_lone_surrogate_is_repaired_and_the_session_goes_on(
    gateway: _Gateway,
) -> None:
    session_id = gateway.open_session()

    assert gateway.send(session_id, _BROKEN).status_code == 200
    assert gateway.model.user_texts() == [_REPAIRED]
    assert gateway.send(session_id, "and now?").status_code == 200
    assert gateway.model.user_texts() == [_REPAIRED, "and now?"]


def test_the_history_and_the_events_of_the_session_stay_readable(gateway: _Gateway) -> None:
    session_id = gateway.open_session()
    gateway.send(session_id, _BROKEN)

    events = gateway.http.get(f"/sessions/{session_id}/events", params={"limit": 500})
    transcript = gateway.http.get(f"/sessions/{gateway.agent(session_id)._session_id}/messages")

    assert events.status_code == 200
    assert transcript.status_code == 200
    assert transcript.json()["messages"][0]["content"] == _REPAIRED


def test_an_escaped_surrogate_pair_is_still_the_character_it_encodes(gateway: _Gateway) -> None:
    session_id = gateway.open_session()
    assert gateway.send(session_id, "hi \U0001f600").status_code == 200
    assert gateway.model.user_texts() == ["hi \U0001f600"]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (
            "/v1/chat/completions",
            {"messages": [{"role": "user", "content": _BROKEN}]},
        ),
        ("/channels/web-form/inbound", {"sender_id": "someone", "text": _BROKEN}),
    ],
    ids=["openai", "channel-webhook"],
)
def test_the_other_routes_that_start_a_turn_repair_it_too(
    gateway: _Gateway, path: str, body: dict[str, Any]
) -> None:
    assert gateway.post(path, body).status_code == 200
    assert _REPAIRED in gateway.model.user_texts()[-1]


def test_a_channel_adapter_that_calls_the_agent_directly_gets_a_repaired_turn(
    gateway: _Gateway,
) -> None:
    def runner(session_key: str, text: str) -> str:
        reply = gateway.control_plane.complete_chat(text, session_key=session_key)
        return str(reply["response"])

    router = ChannelRouter(runner, allow_all_when_no_allowlist=True)
    replies = [
        router.dispatch(InboundMessage(channel="telegram", sender_id="7", text=text)).text
        for text in (_BROKEN, "and now?")
    ]

    assert replies == ["fine", "fine"]
    assert _REPAIRED in gateway.model.user_texts()[0]


def test_text_that_reaches_the_agent_without_the_gateway_is_repaired(gateway: _Gateway) -> None:
    """The CLI, the terminal UI, and scheduled tasks all call ``AgentSession.chat``."""
    session_id = gateway.open_session()
    agent = gateway.agent(session_id)

    assert agent.chat(_BROKEN, surface="cli") == "fine"
    assert agent.chat("and now?", surface="schedule") == "fine"
    assert gateway.model.user_texts() == [_REPAIRED, "and now?"]


@pytest.mark.parametrize(
    "content",
    [
        _BROKEN,
        [{"type": "text", "text": _BROKEN}],
    ],
    ids=["text", "blocks"],
)
def test_a_session_that_is_already_damaged_recovers(
    gateway: _Gateway, content: str | list[dict[str, Any]]
) -> None:
    session_id = gateway.open_session()
    memory = gateway.agent(session_id).memory
    broken_reply = [{"type": "text", "text": _BROKEN}]
    memory.seed_history(
        [Message(role="user", content=content), Message(role="assistant", content=broken_reply)]
    )

    assert gateway.send(session_id, "still there?").status_code == 200
    assert gateway.model.user_texts() == [_REPAIRED, "still there?"]
    assert not any(_is_broken(message) for message in memory.history)


@pytest.mark.parametrize(
    ("deltas", "reply"),
    [
        (("one \ud800", " two"), "one \ufffd two"),
        (("smile \ud83d", "\ude00!"), "smile \U0001f600!"),
        (("cut off \ud83d",), "cut off \ufffd"),
    ],
    ids=["lone", "pair-split-over-two-deltas", "lone-at-the-end"],
)
def test_a_lone_surrogate_from_the_model_is_repaired(
    gateway: _Gateway, deltas: tuple[str, ...], reply: str
) -> None:
    session_id = gateway.open_session()
    gateway.model.deltas = deltas

    response = gateway.send(session_id, "say something")
    events = gateway.http.get(f"/sessions/{session_id}/events", params={"limit": 500})

    assert response.status_code == 200
    assert response.json()["response"] == reply
    streamed = [e["payload"]["text"] for e in events.json()["events"] if "delta" in e["event_type"]]
    assert "".join(streamed) == reply
    assert gateway.send(session_id, "and now?").status_code == 200


def test_a_request_the_gateway_rejects_says_why(gateway: _Gateway) -> None:
    """A validation error repeats the input, so it failed to encode as well."""
    session_id = gateway.open_session()
    response = gateway.post(f"/sessions/{session_id}/messages", {"prompt": [_BROKEN]})
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_a_route_that_starts_no_turn_repairs_its_text(gateway: _Gateway) -> None:
    gateway.open_session()
    fact = {"group": "user_profile", "text": f"My code word is {_BROKEN}"}
    response = gateway.post("/memory/facts", fact)
    assert response.status_code == 200
    assert _REPAIRED in json.dumps(gateway.http.get("/memory").json(), ensure_ascii=False)
