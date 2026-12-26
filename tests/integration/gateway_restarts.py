"""A real gateway that a test can restart, with a fake model behind it.

Leaving the ``run_gateway`` block is the restart: the next one starts with nothing in
memory and the same Hachi home. Only the model is fake: a local OpenAI-compatible server
that calls the tool the prompt names.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.gateway_server import _build_gateway_control_plane
from hachi.core.config import get_hachi_paths
from hachi.core.security import generate_permissions_og
from hachi.gateway.control_plane import GatewayControlPlane, GatewayHTTPServer
from hachi.gateway.orchestrator import AgentSession

TOKEN = "resume-token"
OTHER_TOKEN = "another-token"
CONNECT = {"client_id": "t", "surface": "web", "protocol_version": "1.0"}
COST_OF_A_TURN = 0.0125  # 1,000 tokens in and 1,000 out on gpt-4o


@dataclass
class Model:
    """What the fake model received, and what it does with it."""

    requests: list[list[dict[str, Any]]] = field(default_factory=list)
    fails: bool = False
    hold: threading.Event | None = None  # It answers a chat when this is set.
    preamble: tuple[str, ...] = ()  # It sends these pieces before it waits and answers.
    tokens: int = 1_000  # What it reports for each request, and again for each answer.

    def user_texts(self) -> list[str]:
        """Return the text of each user message in the last request."""
        return self._texts("user")

    def reply_texts(self) -> list[str]:
        """Return the text of each earlier reply in the last request."""
        return self._texts("assistant")

    def _texts(self, role: str) -> list[str]:
        return [str(m["content"]) for m in self.requests[-1] if m["role"] == role]


class _ModelServer(ThreadingHTTPServer):
    daemon_threads = False  # So server_close() waits for the last answers.


def _model_server(model: Model) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            last = [m for m in body["messages"] if m["role"] != "system"][-1]
            text = str(last.get("content") or "")
            delta: dict[str, Any] = {"content": f"RESULT {text}"}
            if last["role"] == "user" and "CALL " in text:
                call = json.JSONDecoder().raw_decode(text.split("CALL ", 1)[1])[0]
                function = {"name": call["name"], "arguments": json.dumps(call["input"])}
                delta = {"tool_calls": [{"index": 0, "id": "call-1", "function": function}]}
            if model.fails:
                self.send_error(400, "The model is broken")
                return
            if body.get("stream"):
                model.requests.append(body["messages"])
                if model.preamble:
                    pieces = [{"choices": [{"delta": {"content": t}}]} for t in model.preamble]
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write("".join(f"data: {json.dumps(p)}\n\n" for p in pieces).encode())
                    self.wfile.flush()
                if model.hold is not None:
                    assert model.hold.wait(timeout=20)
                usage = {"prompt_tokens": model.tokens, "completion_tokens": model.tokens}
                chunks = [{"choices": [{"delta": delta}]}, {"choices": [], "usage": usage}]
                lines = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
                payload = lines + "data: [DONE]\n\n"
            else:
                payload = json.dumps({"choices": [{"message": {"content": "First title"}}]})
            if not (body.get("stream") and model.preamble):
                self.send_response(200)
                self.end_headers()
            self.wfile.write(payload.encode())

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            """Keep the test output clean."""

    return _ModelServer(("127.0.0.1", 0), Handler)


def _write_settings(base_url: str, limits: str = "") -> None:
    paths = get_hachi_paths()
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.global_config_toml.write_text(
        '[memory]\nbackend = "fts5_only"\n\n'
        '[provider]\nkind = "openai-compatible"\nmodel = "gpt-4o"\n'
        f'base_url = "{base_url}"\n\n[limits]\n{limits}\n',
        encoding="utf-8",
    )


@dataclass
class World:
    """The fake model, and the settings that point at it."""

    model: Model
    base_url: str

    def set_limits(self, limits: str) -> None:
        _write_settings(self.base_url, limits)


@contextmanager
def run_world() -> Iterator[World]:
    """Start the fake model and point the settings of the current home at it."""
    model = Model()
    server = _model_server(model)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    _write_settings(base_url)
    yield World(model, base_url)
    if model.hold is not None:  # Else its error is on stderr 20 seconds later, in another test.
        model.hold.set()
    server.shutdown()
    server.server_close()
    thread.join()


class CountingRuntime(_InProcessGatewayRuntime):
    """The real runtime, which also counts the agents it starts."""

    def __init__(self) -> None:
        super().__init__()
        self.boots: list[str] = []
        self.hold_boot: threading.Event | None = None
        self.boot_started = threading.Event()

    def _boot_session_agent(
        self, session_id: str, resume_session_id: str | None = None
    ) -> AgentSession:
        self.boots.append(session_id)
        self.boot_started.set()
        if self.hold_boot is not None:
            assert self.hold_boot.wait(timeout=20)
        return super()._boot_session_agent(session_id, resume_session_id)


@dataclass
class Gateway:
    """One gateway process, as a client with one token sees it."""

    http: httpx.Client
    runtime: CountingRuntime
    plane: GatewayControlPlane

    def open_session(self) -> str:
        response = self.http.post("/sessions", json=CONNECT)
        response.raise_for_status()
        return str(response.json()["session_id"])

    def open_chats(self, count: int) -> list[str]:
        """Open chats one after the other, each with a message of its own, and return their ids."""
        chats = []
        for number in range(count):
            chats.append(self.open_session())
            self.say(chats[-1], f"message {number}")
        return chats

    def post(self, session_id: str, prompt: str) -> httpx.Response:
        return self.http.post(f"/sessions/{session_id}/messages", json={"prompt": prompt})

    def say(self, session_id: str, prompt: str) -> str:
        response = self.post(session_id, prompt)
        assert response.status_code == 200, response.text
        return str(response.json()["response"])

    def call_tool(self, session_id: str, name: str, **tool_input: object) -> str:
        call = json.dumps({"name": name, "input": tool_input})
        return self.say(session_id, f"CALL {call}")

    def events(self, session_id: str, after: int = 0) -> list[dict[str, Any]]:
        params = {"after": after, "limit": 500}
        response = self.http.get(f"/sessions/{session_id}/events", params=params)
        response.raise_for_status()
        return list(response.json()["events"])


@contextmanager
def run_gateway(token: str | None = TOKEN) -> Iterator[Gateway]:
    """Run one gateway process: leaving the block is the restart."""
    runtime = CountingRuntime()
    plane = _build_gateway_control_plane(runtime=runtime, support=runtime)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with pytest.MonkeyPatch.context() as patch:
        if token is None:
            patch.setenv("HACHI_GATEWAY_NO_AUTH", "1")
        server = GatewayHTTPServer(plane, auth_token=token)
        url = f"http://127.0.0.1:{server.start()}"
        try:
            with httpx.Client(base_url=url, headers=headers, timeout=60) as http:
                yield Gateway(http, runtime, plane)
        finally:
            runtime.shutdown()
            server.stop()


@dataclass(frozen=True)
class Ids:
    """The two ids of one conversation."""

    gateway: str
    saved: str

    def __iter__(self) -> Iterator[str]:
        return iter((self.gateway, self.saved))


def first_run(*prompts: str, token: str | None = TOKEN) -> Ids:
    """Have a conversation in one gateway process, and return its ids."""
    with run_gateway(token) as gateway:
        session_id = gateway.open_session()
        for prompt in prompts or ("first",):
            gateway.say(session_id, prompt)
        return Ids(session_id, str(gateway.runtime._agents[session_id]._session_id))


def sql(statement: str, *values: object) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(get_hachi_paths().sessions_db)) as conn:
        rows = conn.execute(statement, values).fetchall()
        conn.commit()
        return rows


def set_tier(tier: str, allowed: Path | None = None) -> None:
    rules = generate_permissions_og(tier, custom_paths=[str(allowed)] if allowed else None)
    get_hachi_paths().permissions_file.write_text(rules, encoding="utf-8")


def pending(gateway: Gateway) -> list[dict[str, Any]]:
    return list(gateway.http.get("/approvals").json()["pending"])


def wait_for_request(gateway: Gateway) -> str:
    for _attempt in range(1_000):
        if requests := pending(gateway):
            return str(requests[0]["request_id"])
        threading.Event().wait(0.02)
    raise AssertionError("nobody was asked for approval")
