from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

_TOKEN = "gateway-e2e-stress-token"
_READY_PREFIX = "GATEWAY_E2E_READY:"
_CHAT_ENTERED = "GATEWAY_E2E_CHAT_ENTERED"

_SERVER_SCRIPT = r"""
from __future__ import annotations

import sys
import threading
from typing import cast
from types import SimpleNamespace

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.gateway_server import _build_gateway_control_plane
from hachi.gateway.control_plane import GatewayHTTPServer
from hachi.gateway.orchestrator import AgentSession

release_chat = threading.Event()


class FakeAgent:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.loop = SimpleNamespace(cancel=lambda: None)

    def chat(self, prompt: str, *, turn: object = None) -> str:
        if prompt == "hold-until-released":
            print("GATEWAY_E2E_CHAT_ENTERED", flush=True)
            if not release_chat.wait(timeout=30):
                raise TimeoutError("test did not release the held chat")
        return f"{self.session_id}|{prompt}"

    def shutdown(self) -> None:
        return None


class StressRuntime(_InProcessGatewayRuntime):
    def _boot_session_agent(
        self, session_id: str, resume_session_id: str | None = None
    ) -> AgentSession:
        return cast(AgentSession, FakeAgent(session_id))


runtime = StressRuntime()
control_plane = _build_gateway_control_plane(runtime=runtime, support=runtime)
server = GatewayHTTPServer(
    control_plane,
    host="127.0.0.1",
    port=0,
    auth_token="gateway-e2e-stress-token",
)
port = server.start()
print(f"GATEWAY_E2E_READY:{port}", flush=True)
for command in sys.stdin:
    if command.strip() == "release":
        release_chat.set()
    elif command.strip() == "shutdown":
        break
server.stop()
runtime.shutdown()
"""


def _start_gateway(home: Path) -> tuple[subprocess.Popen[str], queue.Queue[str], str]:
    """Start a real gateway server process with an isolated home directory."""
    home.mkdir(parents=True)
    environment = os.environ.copy()
    environment.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "XDG_STATE_HOME": str(home / ".local/state"),
            "HACHI_DISABLE_DOTENV_AUTOLOAD": "1",
            "HACHI_GATEWAY_MAX_SESSIONS": "8",
        }
    )
    process = subprocess.Popen(
        [sys.executable, "-c", _SERVER_SCRIPT],
        cwd=Path(__file__).resolve().parents[2],
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    output: queue.Queue[str] = queue.Queue()

    def _read_output() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            output.put(line.rstrip())

    output_reader = threading.Thread(target=_read_output, name="gateway-e2e-output", daemon=True)
    output_reader.start()
    deadline = time.monotonic() + 30
    seen: list[str] = []
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        try:
            line = output.get(timeout=min(0.25, max(0.01, deadline - time.monotonic())))
        except queue.Empty:
            continue
        seen.append(line)
        if line.startswith(_READY_PREFIX):
            return process, output, f"http://127.0.0.1:{line.removeprefix(_READY_PREFIX)}"

    process.terminate()
    process.wait(timeout=10)
    output_reader.join(timeout=2)
    details = seen
    while not output.empty():
        details.append(output.get_nowait())
    raise RuntimeError(
        f"gateway process did not become ready (exit {process.returncode}): {' | '.join(details)}"
    )


def _create_session(base_url: str, index: int) -> str:
    """Create one session over the gateway HTTP API."""
    with httpx.Client(timeout=20) as client:
        response = client.post(
            f"{base_url}/sessions",
            headers={"Authorization": f"Bearer {_TOKEN}"},
            json={"client_id": f"stress-{index}", "surface": "e2e"},
        )
    assert response.status_code == 200, response.text
    return str(response.json()["session_id"])


def _send_message(base_url: str, session_id: str, prompt: str) -> httpx.Response:
    """Send one message over the gateway HTTP API."""
    return httpx.post(
        f"{base_url}/sessions/{session_id}/messages",
        headers={"Authorization": f"Bearer {_TOKEN}"},
        json={"prompt": prompt},
        timeout=20,
    )


def _stop_gateway(process: subprocess.Popen[str]) -> None:
    """Stop the test gateway process and reap it."""
    if process.poll() is None:
        if process.stdin is not None:
            process.stdin.write("shutdown\n")
            process.stdin.flush()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def test_gateway_http_handles_session_lifecycle_race_and_concurrent_load(
    tmp_path: Path,
) -> None:
    """Exercise authenticated session lifecycle and concurrent chat through a process."""
    process, output, base_url = _start_gateway(tmp_path / "hachi-home")
    headers = {"Authorization": f"Bearer {_TOKEN}"}
    try:
        with httpx.Client(base_url=base_url, timeout=10) as client:
            assert client.get("/health").status_code == 200
            assert client.get("/sessions").status_code == 401
            assert (
                client.post(
                    "/sessions",
                    json={"client_id": "unauthorized", "surface": "e2e"},
                ).status_code
                == 401
            )

        session_ids = [_create_session(base_url, index) for index in range(8)]

        rejected = httpx.post(
            f"{base_url}/sessions",
            headers=headers,
            json={"client_id": "over-limit", "surface": "e2e"},
            timeout=10,
        )
        assert rejected.status_code == 400

        held_chat: dict[str, httpx.Response] = {}
        held_session = session_ids[0]
        chat_thread = threading.Thread(
            target=lambda: held_chat.setdefault(
                "response", _send_message(base_url, held_session, "hold-until-released")
            ),
            name="gateway-e2e-held-chat",
        )
        chat_thread.start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                line = output.get(timeout=0.25)
            except queue.Empty:
                if process.poll() is not None:
                    break
                continue
            if line == _CHAT_ENTERED:
                break
        else:
            pytest.fail("the held chat never reached the runtime")
        assert process.poll() is None, "gateway exited while the chat was held"

        started = time.monotonic()
        closed = httpx.delete(f"{base_url}/sessions/{held_session}", headers=headers, timeout=10)
        close_elapsed = time.monotonic() - started
        assert closed.status_code == 200, closed.text
        assert close_elapsed < 2, f"session close took {close_elapsed:.2f}s during an active turn"
        assert chat_thread.is_alive(), "held chat unexpectedly finished before release"

        assert process.stdin is not None
        process.stdin.write("release\n")
        process.stdin.flush()
        chat_thread.join(timeout=15)
        assert not chat_thread.is_alive(), "held chat did not finish after release"
        assert held_chat["response"].status_code == 200
        assert held_chat["response"].json()["response"] == (f"{held_session}|hold-until-released")

        active_sessions = session_ids[1:]
        jobs = [
            (session_id, f"turn-{session_index}-{turn_index}")
            for session_index, session_id in enumerate(active_sessions)
            for turn_index in range(8)
        ]

        def _run_job(job: tuple[str, str]) -> tuple[str, httpx.Response]:
            session_id, prompt = job
            return prompt, _send_message(base_url, session_id, prompt)

        with ThreadPoolExecutor(max_workers=32) as pool:
            results = list(pool.map(_run_job, jobs))

        for prompt, response in results:
            assert response.status_code == 200, response.text
            assert response.json()["response"].endswith(f"|{prompt}")

        with ThreadPoolExecutor(max_workers=8) as pool:
            close_responses = list(
                pool.map(
                    lambda session_id: httpx.delete(
                        f"{base_url}/sessions/{session_id}",
                        headers=headers,
                        timeout=10,
                    ),
                    active_sessions,
                )
            )
        assert all(response.status_code == 200 for response in close_responses)
        assert httpx.get(f"{base_url}/health", timeout=10).status_code == 200
    finally:
        _stop_gateway(process)
