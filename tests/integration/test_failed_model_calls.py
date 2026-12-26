"""What a person reads when Hachi can't use the model: one sentence, and what to do next."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.cli.waiting_notice import WaitingNotice
from hachi.core.config import get_hachi_paths
from hachi.core.llm import Message, create_llm_client
from hachi.gateway.errors import register_provider_error_handlers

# The program that `hachi` runs, in a process of its own.
HACHI = [sys.executable, "-c", "from hachi.cli.main import app; app()"]


class _RefusingServer(BaseHTTPRequestHandler):
    """Refuses every key, in the words that both model protocols use."""

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        body = json.dumps(
            {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}}
        ).encode()
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Keep the server quiet."""


@pytest.fixture
def refusing_server() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RefusingServer)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def use_provider(
    isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str, str], None]:
    """Return a function that saves a provider, with a key for it in the environment."""
    monkeypatch.setenv("OWN_KEY", "a-key")
    monkeypatch.setattr("hachi.core.agent._loop._LLM_RETRY_BASE_DELAY", 0.0)
    # On a busy computer, the line about a long wait would be on stderr beside the error.
    late = partial(WaitingNotice, first_after=3600.0, server_after=3600.0)
    monkeypatch.setattr("hachi.cli.launch.WaitingNotice", late)

    def _save(kind: str, address: str) -> None:
        settings = get_hachi_paths().global_config_toml
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(
            f'[provider]\nkind = "{kind}"\nmodel = "m"\nbase_url = "{address}"\n'
            'api_key_env = "OWN_KEY"\n[memory]\nbackend = "in_memory"\n',
            encoding="utf-8",
        )

    return _save


KINDS = pytest.mark.parametrize("kind", ["anthropic", "openai-compatible"])


@KINDS
def test_a_refused_key_names_the_command_that_replaces_it(
    use_provider: Callable[[str, str], None], refusing_server: str, kind: str
) -> None:
    """BB-445: ``hachi run`` printed the provider's raw answer, and nothing to do about it."""
    use_provider(kind, refusing_server)

    result = CliRunner().invoke(app, ["run", "do it"])

    assert result.exit_code == 1
    assert result.stderr == (
        "Error: The model provider refused the API key (status 401: bad key). "
        "Run hachi quickstart to enter another one.\n"
    )


@KINDS
def test_a_server_that_does_not_run_is_named(
    use_provider: Callable[[str, str], None], kind: str
) -> None:
    """BB-445: the error was "Connection error." and named neither the server nor a command."""
    use_provider(kind, "http://127.0.0.1:9")

    result = CliRunner().invoke(app, ["run", "do it"])

    assert result.exit_code == 1
    assert len(result.stderr.splitlines()) == 1
    assert "http://127.0.0.1:9" in result.stderr
    assert "Start it, or run hachi quickstart" in result.stderr


@KINDS
@pytest.mark.parametrize("address", ["127.0.0.1:9", "http://127.0.0.1:x", "http://[::1"])
def test_an_address_with_a_mistake_is_explained(
    use_provider: Callable[[str, str], None], kind: str, address: str
) -> None:
    """BB-599: the error was "Invalid port: 'x'" or "Hachi can't reach ://"."""
    use_provider(kind, address)

    result = CliRunner().invoke(app, ["run", "do it"])

    assert result.exit_code == 1
    assert len(result.stderr.splitlines()) == 1
    assert "`base_url`" in result.stderr
    assert "such as http://127.0.0.1:8000/v1" in result.stderr


def test_the_gateway_explains_an_address_with_a_mistake() -> None:
    """BB-599: the web chat got status 500 and no reason."""
    api = FastAPI()
    register_provider_error_handlers(api)

    @api.post("/turn")
    def turn() -> None:
        httpx.post("http://127.0.0.1:x")

    response = TestClient(api).post("/turn")

    assert response.status_code == 503
    assert response.json()["code"] == "provider_not_configured"
    assert "`base_url`" in response.json()["message"]


@KINDS
def test_the_web_chat_and_the_tui_get_the_same_sentence(
    use_provider: Callable[[str, str], None], refusing_server: str, kind: str
) -> None:
    """BB-445: without a network, an Anthropic model answered with "Internal server error"."""
    gateway = FastAPI()
    register_provider_error_handlers(gateway)

    @gateway.get("/{address:path}")
    def call_the_model(address: str) -> None:
        client = create_llm_client(
            {"kind": kind, "model": "m", "base_url": address, "api_key_env": "OWN_KEY"}
        )
        client.generate([Message(role="user", content="hello")])

    web = TestClient(gateway, raise_server_exceptions=False)
    refused = web.get(f"/{refusing_server}")
    unreachable = web.get("/http://127.0.0.1:9")

    assert (refused.status_code, refused.json()["code"]) == (401, "provider_error")
    assert "hachi quickstart" in refused.json()["message"]
    assert (unreachable.status_code, unreachable.json()["code"]) == (503, "provider_unavailable")
    assert "http://127.0.0.1:9" in unreachable.json()["message"]


def test_a_provider_far_away_that_cannot_be_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-445: the advice for the user's network differs from the one for a stopped server."""
    from hachi.gateway.errors import explain_failed_call

    request = httpx.Request("POST", "https://api.example.com/v1/chat/completions?key=secret")
    failure = httpx.ConnectError("[Errno 8] nodename nor servname provided", request=request)

    sentence = explain_failed_call(failure)

    assert "https://api.example.com" in sentence
    assert "hachi doctor --live" in sentence
    assert "secret" not in sentence


def test_a_run_without_a_key_prints_one_sentence_and_logs_the_rest(
    isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-445: six lines from Hachi's log came before the error."""
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OLLAMA_HOST"):
        monkeypatch.delenv(name, raising=False)

    result = subprocess.run(
        [*HACHI, "run", "hello"], capture_output=True, text=True, timeout=120, check=False
    )

    assert (result.returncode, result.stdout) == (1, "")
    assert result.stderr == (
        "Error: Hachi can't use a model yet: ANTHROPIC_API_KEY must be provided or set in the "
        "environment. Run hachi quickstart to set one up.\n"
    )
    log = (get_hachi_paths().state_dir / "gateway.log").read_text(encoding="utf-8")
    assert "booting with an unconfigured client" in log
