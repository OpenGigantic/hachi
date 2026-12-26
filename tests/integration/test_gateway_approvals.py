"""BB-1346: a gateway session asks before it does what the guided tier denies.

Each test runs the real gateway server over HTTP with real agent sessions.
Only the model is fake: a local OpenAI-compatible server that calls the tool the prompt names.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.gateway_server import _build_gateway_control_plane
from hachi.client.gateway import GatewayClient
from hachi.core.config import get_hachi_paths
from hachi.core.security import generate_permissions_og
from hachi.gateway.control_plane import GatewayHTTPServer
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.jobs import Schedule, ScheduleKind, ScheduleStore
from hachi.tui.cockpit.data import CockpitData

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the commands under test are POSIX")

_TOKEN = "approval-test-token"
_WAIT_SECONDS = 20.0
_T = TypeVar("_T")


class _ToolCallingModel(BaseHTTPRequestHandler):
    """An OpenAI-compatible model that calls the tool named after ``CALL`` in the prompt.

    Once it has the tool's result, it answers with that result.
    """

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        last = [message for message in body["messages"] if message["role"] != "system"][-1]
        text = str(last.get("content") or "")
        delta: dict[str, Any] = {"content": f"RESULT {text}"}
        if last["role"] == "user" and body.get("tools") and "CALL " in text:
            call = json.JSONDecoder().raw_decode(text.split("CALL ", 1)[1])[0]
            function = {"name": call["name"], "arguments": json.dumps(call["input"])}
            delta = {"tool_calls": [{"index": 0, "id": "call-1", "function": function}]}
        if body.get("stream"):
            chunk = json.dumps({"choices": [{"delta": delta, "finish_reason": "stop"}]})
            payload = f"data: {chunk}\n\ndata: [DONE]\n\n"
        else:
            payload = json.dumps({"choices": [{"message": {"content": "ok"}}]})
        self.send_response(200)
        self.end_headers()
        self.wfile.write(payload.encode())

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Keep the test output clean."""


@dataclass
class _Gateway:
    """A running gateway, and the folders its permissions file names."""

    base_url: str
    allowed: Path
    outside: Path
    blocked: Path
    turns: ThreadPoolExecutor

    def client(self) -> httpx.Client:
        headers = {"Authorization": f"Bearer {_TOKEN}"}
        return httpx.Client(base_url=self.base_url, headers=headers, timeout=60)

    def open_session(self) -> str:
        with self.client() as client:
            response = client.post(
                "/sessions",
                json={"client_id": "t", "surface": "web", "protocol_version": "1.0"},
            )
        response.raise_for_status()
        return str(response.json()["session_id"])

    def start_turn(self, session_id: str, tool: str, **tool_input: object) -> Future[str]:
        """Ask the model to call *tool*, on another thread, and return the reply to come."""
        prompt = "CALL " + json.dumps({"name": tool, "input": tool_input})

        def send() -> str:
            with self.client() as client:
                response = client.post(f"/sessions/{session_id}/messages", json={"prompt": prompt})
            response.raise_for_status()
            return str(response.json()["response"])

        return self.turns.submit(send)

    def pending(self) -> list[dict[str, Any]]:
        with self.client() as client:
            response = client.get("/approvals")
        response.raise_for_status()
        return list(response.json()["pending"])

    def wait_for_pending(self, count: int = 1) -> list[dict[str, Any]]:
        return _wait_for(lambda: found if len(found := self.pending()) >= count else None)

    def decide(self, request_id: str, action: str) -> int:
        with self.client() as client:
            return client.post(f"/approvals/{request_id}", json={"action": action}).status_code

    def events(self, session_id: str, event_type: str) -> list[dict[str, Any]]:
        with self.client() as client:
            response = client.get(f"/sessions/{session_id}/events", params={"limit": 500})
        response.raise_for_status()
        events = response.json()["events"]
        return [event["payload"] for event in events if event["event_type"] == event_type]


def _wait_for(probe: Callable[[], _T | None]) -> _T:
    """Return the first value *probe* gives, or fail after a deadline."""
    deadline = time.monotonic() + _WAIT_SECONDS
    while time.monotonic() < deadline:
        value = probe()
        if value is not None:
            return value
        threading.Event().wait(0.02)
    raise AssertionError("the gateway never reached the expected state")


@contextmanager
def _guided_home(tmp_path: Path) -> Iterator[tuple[Path, Path, Path]]:
    """Run the fake model, and set up a guided tier with one allowed and one blocked folder."""
    folders = (tmp_path / "allowed", tmp_path / "outside", tmp_path / "blocked")
    for folder in folders:
        folder.mkdir()
    allowed, _outside, blocked = folders
    model = ThreadingHTTPServer(("127.0.0.1", 0), _ToolCallingModel)
    model_thread = threading.Thread(target=model.serve_forever)
    model_thread.start()
    paths = get_hachi_paths()
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.global_config_toml.write_text(
        '[memory]\nbackend = "fts5_only"\n\n'
        '[permissions]\ntier = "guided"\n\n'
        "[capabilities.github]\nenabled = true\nconfigured = true\n\n"
        '[provider]\nkind = "openai-compatible"\nmodel = "fake"\n'
        f'base_url = "http://127.0.0.1:{model.server_address[1]}/v1"\n',
        encoding="utf-8",
    )
    rules = generate_permissions_og("guided", custom_paths=[str(allowed)])
    rules = re.sub(r"(?m)^blocked_paths=.*$", f"blocked_paths={blocked}", rules)
    paths.permissions_file.write_text(rules, encoding="utf-8")
    try:
        yield folders
    finally:
        model.shutdown()
        model.server_close()
        model_thread.join()


@contextmanager
def _serving(tmp_path: Path, runtime: _InProcessGatewayRuntime) -> Iterator[_Gateway]:
    """Serve *runtime* over HTTP."""
    with _guided_home(tmp_path) as (allowed, outside, blocked):
        control_plane = _build_gateway_control_plane(runtime=runtime, support=runtime)
        server = GatewayHTTPServer(control_plane, auth_token=_TOKEN)
        port = server.start()
        turns = ThreadPoolExecutor(max_workers=8)
        try:
            yield _Gateway(f"http://127.0.0.1:{port}", allowed, outside, blocked, turns)
        finally:
            runtime.shutdown()
            server.stop()
            turns.shutdown(wait=True)


@pytest.fixture
def gateway(isolated_hachi_home: Path, tmp_path: Path) -> Iterator[_Gateway]:
    with _serving(tmp_path, _InProcessGatewayRuntime()) as served:
        yield served


class _ImpatientRuntime(_InProcessGatewayRuntime):
    """The real runtime, with a person who has only a moment to answer."""

    def _boot_session_agent(
        self, session_id: str, resume_session_id: str | None = None
    ) -> AgentSession:
        return boot_agent(
            resume_session_id=resume_session_id, session_id=session_id, approval_timeout=0.3
        )


@pytest.fixture
def impatient_gateway(isolated_hachi_home: Path, tmp_path: Path) -> Iterator[_Gateway]:
    with _serving(tmp_path, _ImpatientRuntime()) as served:
        yield served


@pytest.mark.parametrize("action", ["approve", "allow_once"])
def test_an_approved_command_runs_after_one_request(gateway: _Gateway, action: str) -> None:
    session_id = gateway.open_session()
    made = gateway.allowed / "made"

    turn = gateway.start_turn(
        session_id, "run_terminal_command", command=f"touch {made}", cwd=str(gateway.allowed)
    )
    [request] = gateway.wait_for_pending()

    assert request["target"] == f"touch {made}"
    assert str(gateway.allowed) in request["reason"]
    assert request["session_id"] == session_id
    assert not made.exists()
    assert not turn.done()
    assert gateway.decide(request["request_id"], action) == 200
    turn.result(timeout=_WAIT_SECONDS)
    assert made.exists()
    asked = gateway.events(session_id, "permission.requested")
    assert [event["request_id"] for event in asked] == [request["request_id"]]
    decided = gateway.events(session_id, "permission.decided")
    assert [event["decision"] for event in decided] == [action]


def test_a_denied_command_does_not_run(gateway: _Gateway) -> None:
    session_id = gateway.open_session()
    made = gateway.allowed / "made"

    turn = gateway.start_turn(session_id, "run_terminal_command", command=f"touch {made}")
    [request] = gateway.wait_for_pending()
    assert gateway.decide(request["request_id"], "deny") == 200

    assert "Permission Denied" in turn.result(timeout=_WAIT_SECONDS)
    assert not made.exists()
    assert gateway.decide(request["request_id"], "approve") == 404


def test_approve_lasts_for_the_session_and_allow_once_does_not(gateway: _Gateway) -> None:
    session_id = gateway.open_session()
    note = gateway.outside / "note.txt"
    note.write_text("from outside", encoding="utf-8")

    for action in ("allow_once", "approve"):
        turn = gateway.start_turn(session_id, "read_file", path=str(note))
        [request] = gateway.wait_for_pending()
        assert request["operation"] == "read"
        assert request["target"] == str(note.resolve())
        assert gateway.decide(request["request_id"], action) == 200
        assert "from outside" in turn.result(timeout=_WAIT_SECONDS)

    turn = gateway.start_turn(session_id, "read_file", path=str(note))
    assert "from outside" in turn.result(timeout=_WAIT_SECONDS)
    assert len(gateway.events(session_id, "permission.requested")) == 2


@pytest.mark.parametrize(
    ("tool", "tool_input", "asked"),
    [
        (
            "github_create_issue",
            {"owner": "someone", "repo": "project", "title": "Hi"},
            ("github_create_issue", "Create issue 'Hi' in someone/project"),
        ),
        (
            "add_mcp_server",
            {"name": "notes", "command": "npx", "args": "-y notes-server"},
            ("add_mcp_server", "Register MCP server 'notes'"),
        ),
    ],
)
def test_a_destructive_action_asks_once(
    gateway: _Gateway, tool: str, tool_input: dict[str, str], asked: tuple[str, str]
) -> None:
    session_id = gateway.open_session()

    turn = gateway.start_turn(session_id, tool, **tool_input)
    [request] = gateway.wait_for_pending()
    assert request["operation"] == "action"
    assert (request["tool"], request["target"]) == asked
    assert gateway.decide(request["request_id"], "deny") == 200

    assert "denied" in turn.result(timeout=_WAIT_SECONDS)
    assert len(gateway.events(session_id, "permission.requested")) == 1


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("read_file", {"path": "{blocked}/key"}),
        ("write_file", {"path": "{blocked}/new", "content": "x"}),
        ("run_terminal_command", {"command": "cat {blocked}/key"}),
        ("run_terminal_command", {"command": "grep secret {blocked}/key"}),
        ("run_terminal_command", {"command": "grep secret key", "cwd": "{blocked}"}),
        ("run_shell_script", {"script": "cat {blocked}/key"}),
        ("run_terminal_command", {"command": "rm -rf {blocked}"}),
    ],
)
def test_a_hard_restriction_is_refused_without_asking(
    gateway: _Gateway, tool: str, tool_input: dict[str, str]
) -> None:
    (gateway.blocked / "key").write_text("secret-value", encoding="utf-8")
    session_id = gateway.open_session()
    folders = {"blocked": str(gateway.blocked), "allowed": str(gateway.allowed)}
    filled = {name: value.format(**folders) for name, value in tool_input.items()}

    reply = gateway.start_turn(session_id, tool, **filled).result(timeout=_WAIT_SECONDS)

    assert "Permission Denied" in reply
    assert "secret-value" not in reply
    assert gateway.events(session_id, "permission.requested") == []
    assert (gateway.blocked / "key").exists()


def test_an_unanswered_request_is_denied(impatient_gateway: _Gateway) -> None:
    session_id = impatient_gateway.open_session()
    made = impatient_gateway.allowed / "made"

    turn = impatient_gateway.start_turn(session_id, "run_terminal_command", command=f"touch {made}")

    assert "approval timed out" in turn.result(timeout=_WAIT_SECONDS)
    [asked] = impatient_gateway.events(session_id, "permission.requested")
    assert impatient_gateway.pending() == []
    assert impatient_gateway.decide(asked["request_id"], "approve") == 404
    assert not made.exists()


@pytest.mark.parametrize(("choice", "runs"), [("allow", True), ("always", True), ("deny", False)])
def test_the_terminal_ui_answers_a_request(gateway: _Gateway, choice: str, runs: bool) -> None:
    session_id = gateway.open_session()
    made = gateway.allowed / "made"
    turn = gateway.start_turn(session_id, "run_terminal_command", command=f"touch {made}")
    [request] = gateway.wait_for_pending()

    answer = CockpitData(GatewayClient(gateway.base_url, _TOKEN)).decide_approval(
        request["request_id"], choice
    )

    assert answer == {"resolved": True}
    turn.result(timeout=_WAIT_SECONDS)
    assert made.exists() is runs


class _LimitedRuntime(_InProcessGatewayRuntime):
    """The real runtime, with other limits on how long tools and turns may take."""

    def __init__(self, **limits: float) -> None:
        super().__init__()
        self._limits = limits

    def _boot_session_agent(
        self, session_id: str, resume_session_id: str | None = None
    ) -> AgentSession:
        agent = super()._boot_session_agent(session_id, resume_session_id)
        for name, seconds in self._limits.items():
            setattr(agent.loop, name, seconds)
        return agent


def test_the_wait_for_a_person_does_not_count_as_tool_time(
    isolated_hachi_home: Path, tmp_path: Path
) -> None:
    tool_timeout = 4.0
    runtime = _LimitedRuntime(per_tool_timeout_seconds=tool_timeout)
    with _serving(tmp_path, runtime) as gateway:
        session_id = gateway.open_session()
        made = gateway.allowed / "made"
        turn = gateway.start_turn(session_id, "run_terminal_command", command=f"touch {made}")
        [request] = gateway.wait_for_pending()
        answer_at = time.monotonic() + tool_timeout * 1.25
        _wait_for(lambda: True if time.monotonic() > answer_at else None)

        assert gateway.decide(request["request_id"], "allow_once") == 200

        assert "timed out" not in turn.result(timeout=_WAIT_SECONDS)
        assert made.exists()


def test_the_wait_for_a_person_does_not_use_up_the_turn(
    isolated_hachi_home: Path, tmp_path: Path
) -> None:
    """BB-1136: the turn ended while a person read the question, and the command didn't run."""
    turn_time = 4.0
    with _serving(tmp_path, _LimitedRuntime(max_wall_seconds=turn_time)) as gateway:
        session_id = gateway.open_session()
        made = gateway.allowed / "made"
        turn = gateway.start_turn(session_id, "run_terminal_command", command=f"touch {made}")
        [request] = gateway.wait_for_pending()
        answer_at = time.monotonic() + turn_time * 1.25
        _wait_for(lambda: True if time.monotonic() > answer_at else None)

        assert gateway.decide(request["request_id"], "allow_once") == 200

        assert "TIME LIMIT" not in turn.result(timeout=_WAIT_SECONDS)
        assert made.exists()


def test_a_turn_still_ends_after_its_own_time(isolated_hachi_home: Path, tmp_path: Path) -> None:
    with _serving(tmp_path, _LimitedRuntime(max_wall_seconds=4.0)) as gateway:
        session_id = gateway.open_session()
        turn = gateway.start_turn(session_id, "run_terminal_command", command="sleep 60")
        [request] = gateway.wait_for_pending()
        time.sleep(1.0)

        assert gateway.decide(request["request_id"], "allow_once") == 200

        assert "Command timed out" in turn.result(timeout=30)


@pytest.mark.parametrize("how", ["interrupt", "close"])
def test_stopping_the_session_denies_the_waiting_request(gateway: _Gateway, how: str) -> None:
    session_id = gateway.open_session()
    made = gateway.allowed / "made"
    turn = gateway.start_turn(session_id, "run_terminal_command", command=f"touch {made}")
    [request] = gateway.wait_for_pending()

    with gateway.client() as client:
        if how == "interrupt":
            stopped = client.post(f"/sessions/{session_id}/interrupt")
        else:
            stopped = client.delete(f"/sessions/{session_id}")

    assert stopped.status_code == 200
    assert gateway.pending() == []
    assert gateway.decide(request["request_id"], "approve") == 404
    turn.result(timeout=5)
    assert not made.exists()


def test_stopping_the_gateway_releases_the_waiting_turn(
    isolated_hachi_home: Path, tmp_path: Path
) -> None:
    runtime = _InProcessGatewayRuntime()
    with _serving(tmp_path, runtime) as gateway:
        session_id = gateway.open_session()
        made = gateway.allowed / "made"
        gateway.start_turn(session_id, "run_terminal_command", command=f"touch {made}")
        gateway.wait_for_pending()

        runtime.shutdown()

        assert _wait_for(lambda: True if gateway.pending() == [] else None)
        assert not made.exists()


def test_the_gateway_answers_while_every_turn_worker_waits(
    monkeypatch: pytest.MonkeyPatch, isolated_hachi_home: Path, tmp_path: Path
) -> None:
    monkeypatch.setenv("HACHI_GATEWAY_THREAD_LIMITER", "2")
    with _serving(tmp_path, _InProcessGatewayRuntime()) as gateway:
        sessions = [gateway.open_session() for _ in range(2)]
        made = [gateway.allowed / f"made-{index}" for index in range(2)]
        turns = [
            gateway.start_turn(session_id, "run_terminal_command", command=f"touch {path}")
            for session_id, path in zip(sessions, made, strict=True)
        ]
        requests = gateway.wait_for_pending(2)

        with gateway.client() as client:
            assert client.get("/health").status_code == 200
        for request in requests:
            assert gateway.decide(request["request_id"], "allow_once") == 200
        for turn in turns:
            turn.result(timeout=_WAIT_SECONDS)
        assert all(path.exists() for path in made)


def test_an_api_client_with_no_approval_screen_is_refused_at_once(gateway: _Gateway) -> None:
    made = gateway.allowed / "made"
    call = {"name": "run_terminal_command", "input": {"command": f"touch {made}"}}
    with gateway.client() as client:
        response = client.post(
            "/channels/test/inbound",
            json={"sender_id": "someone", "text": "CALL " + json.dumps(call)},
            timeout=_WAIT_SECONDS,
        )

    assert response.status_code == 200
    assert "Permission Denied" in response.json()["reply"]
    assert not made.exists()


def test_a_schedule_in_a_gateway_session_is_refused_at_once(
    isolated_hachi_home: Path, tmp_path: Path
) -> None:
    with _serving(tmp_path, _InProcessGatewayRuntime()) as gateway:
        made = gateway.allowed / "made"
        call = {"name": "run_terminal_command", "input": {"command": f"touch {made}"}}
        schedule = Schedule(
            schedule_id="nightly",
            name="nightly",
            task="CALL " + json.dumps(call),
            kind=ScheduleKind.CRON,
            cron="0 3 * * *",
        )
        ScheduleStore(get_hachi_paths().schedules_file).save([schedule])
        session_id = gateway.open_session()

        with gateway.client() as client:
            assert client.post(f"/schedules/{schedule.schedule_id}/run-now").status_code == 200
            [run] = _wait_for(
                lambda: (
                    [
                        run
                        for job in client.get("/schedules").json()["schedules"]
                        for run in job["runs"]
                        if run["outcome"] != "running"
                    ]
                    or None
                )
            )

        assert run["outcome"] == "refused"
        assert gateway.events(session_id, "permission.requested") == []
        assert not made.exists()


def test_a_sub_agent_is_refused_at_once(gateway: _Gateway) -> None:
    """Even a command the person approved for the session stays closed to a sub-agent."""
    session_id = gateway.open_session()
    made = gateway.allowed / "made"
    command = f"touch {made}"
    turn = gateway.start_turn(session_id, "run_terminal_command", command=command)
    [request] = gateway.wait_for_pending()
    assert gateway.decide(request["request_id"], "approve") == 200
    turn.result(timeout=_WAIT_SECONDS)
    made.unlink()

    task = "CALL " + json.dumps({"name": "run_terminal_command", "input": {"command": command}})
    reply = gateway.start_turn(session_id, "delegate_task", role="coder", task=task)

    assert "Permission Denied" in reply.result(timeout=_WAIT_SECONDS)
    assert len(gateway.events(session_id, "permission.requested")) == 1
    assert not made.exists()


def test_a_parallel_sub_agent_is_refused_at_once(gateway: _Gateway) -> None:
    """It runs in the context of a turn that a person watches, and still can't ask them."""
    session_id = gateway.open_session()
    made = gateway.allowed / "made"
    call = {"name": "run_terminal_command", "input": {"command": f"touch {made}"}}
    tasks = [{"role": "coder", "task": "CALL " + json.dumps(call)}]

    reply = gateway.start_turn(session_id, "delegate_parallel_tasks", tasks=tasks)

    assert "Permission Denied" in reply.result(timeout=_WAIT_SECONDS)
    assert gateway.events(session_id, "permission.requested") == []
    assert not made.exists()


def test_a_run_outside_the_gateway_is_refused_at_once(
    isolated_hachi_home: Path, tmp_path: Path
) -> None:
    """`hachi run "..."`, `hachi schedule run-due`, and the plain REPL have no one to ask."""
    with _guided_home(tmp_path) as (allowed, _outside, _blocked):
        session = boot_agent()
        try:
            made = allowed / "made"
            call = {"name": "run_terminal_command", "input": {"command": f"touch {made}"}}
            started = time.monotonic()
            reply = session.chat("CALL " + json.dumps(call))

            assert time.monotonic() - started < _WAIT_SECONDS
            assert "is not in your allowed commands" in reply
            assert not made.exists()
        finally:
            session.shutdown()
