"""The web UI as `hachi serve` hosts it, in a home of its own, with a stand-in for the model."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.integration.model_server import DECOY_KEYS, ModelServer, configure

REPO = Path(__file__).parents[3]
TOKEN = "token-of-the-test"
# A server that the gateway may call, because the address is public. It belongs to nobody any
# more (RFC 7526), and each call to it ends at the stand-in that the gateway has as its proxy.
PUBLIC_SERVER = "http://192.88.99.1/v1"
_START_SECONDS = 60
_WORD_SECONDS = 0.1
_MOST_WORDS = 600
_HOME_FOLDERS = {
    "HOME": "",
    "XDG_CONFIG_HOME": ".config",
    "XDG_DATA_HOME": ".local/share",
    "XDG_CACHE_HOME": ".cache",
    "XDG_STATE_HOME": ".local/state",
}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _event(delta: dict[str, Any], finish: str | None = None) -> bytes:
    chunk = {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    return f"data: {json.dumps(chunk)}\n\n".encode()


@dataclass
class Answer:
    """What the model streams to one chat request."""

    text: str = "Noted."
    # With this, the model goes on writing words after the text until it is set.
    end: threading.Event | None = None
    call: dict[str, Any] | None = None  # A tool call, in place of the text.
    status: int = 200

    def stream(self) -> Iterator[bytes]:
        if self.call:
            function = {"name": self.call["name"], "arguments": json.dumps(self.call["input"])}
            yield _event({"tool_calls": [{"index": 0, "id": "call-1", "function": function}]})
        else:
            yield _event({"content": self.text})
        for _word in range(_MOST_WORDS):
            if self.end is None or self.end.wait(_WORD_SECONDS):
                break
            yield _event({"content": " word"})
        yield _event({}, "tool_calls" if self.call else "stop")
        usage = {"prompt_tokens": 10, "completion_tokens": 10}
        yield f"data: {json.dumps({'choices': [], 'usage': usage})}\n\ndata: [DONE]\n\n".encode()


@dataclass
class ServedWebUi:
    """A running gateway that serves the built web UI."""

    url: str
    home: Path
    model: ModelServer
    process: subprocess.Popen[bytes]
    answers: list[Answer] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.model.scripted = self._answer

    def _answer(self, request: dict[str, Any]) -> Any:
        """Give each chat the next prepared answer, and leave the other requests alone."""
        if not request["stream"] or not self.answers:
            return None
        answer = self.answers.pop(0)
        if answer.status != 200:
            return answer.status, {}, json.dumps({"error": {"message": "The model is broken."}})
        return 200, {"Content-Type": "text/event-stream"}, answer.stream()

    def address(self, path: str = "/") -> str:
        """Return the address that `hachi serve --open` would open for a page."""
        page, separator, section = path.partition("#")
        assert not separator, f"a section can't be opened with a token: {section}"
        return f"{self.url}{page}#token={TOKEN}"

    def calls_outside(self) -> list[str]:
        """Return the servers of real providers that the gateway tried to reach."""
        return [
            request["body"] for request in self.model.requests if request["body"][-4:] == ":443"
        ]

    def read(self, path: str) -> Any:
        """Return what the gateway has stored, as any client of it would read it."""
        with self.api() as api:
            return api.get(path).raise_for_status().json()

    def api(self) -> httpx.Client:
        headers = {"Authorization": f"Bearer {TOKEN}"}
        return httpx.Client(base_url=self.url, headers=headers, timeout=60)


# Runs `hachi` with the folder in the first argument as the build of the web UI.
_HACHI = """
import sys
from pathlib import Path
import hachi.webui
build = Path(sys.argv.pop(1))
hachi.webui.resolve_frontend_dist = lambda *_args, **_options: build
from hachi.cli.main import app
app()
"""


@contextmanager
def serve(
    home: Path,
    port: int | None = None,
    build: Path | None = None,
    variables: Mapping[str, str] | None = None,
) -> Iterator[ServedWebUi]:
    """Run `hachi serve` with *home* as its home until the block ends.

    It serves the web UI in *build*, or else the one that `npm run build` made. The
    environment variables in *variables* come on top of those that every test needs.
    """
    model = ModelServer()
    threading.Thread(target=model.serve_forever, daemon=True).start()
    port = port or free_port()
    with pytest.MonkeyPatch.context() as patch:
        for name, folder in _HOME_FOLDERS.items():
            patch.setenv(name, str(home / folder))
        for name in DECOY_KEYS:
            patch.delenv(name, raising=False)
        patch.setenv("CHOSEN_KEY", "a-key")
        patch.setenv("HACHI_GATEWAY_API_TOKEN", TOKEN)
        patch.setenv("HACHI_SECRET_STORE", "dotenv")
        patch.delenv("HACHI_GATEWAY_ALLOW_UNAUTHENTICATED", raising=False)
        patch.setenv("OLLAMA_HOST", "http://127.0.0.1:1")
        # A call to a real provider ends at the model server, which refuses and keeps it.
        for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
            patch.setenv(name, model.url)
        patch.setenv("NO_PROXY", "127.0.0.1,localhost")
        for name, value in (variables or {}).items():
            patch.setenv(name, value)
        configure(model)
        hachi = ["-c", _HACHI, str(build or REPO / "frontend/dist")]
        command = [sys.executable, *hachi, "serve", "--port", str(port)]
        with (home / "serve.log").open("wb") as log:
            process = subprocess.Popen(
                command,
                cwd=REPO,
                env=dict(os.environ),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
    try:
        web_ui = ServedWebUi(f"http://127.0.0.1:{port}", home, model, process)
        _wait_until_ready(web_ui)
        yield web_ui
    finally:
        process.terminate()
        try:
            process.wait(20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        model.shutdown()
        model.server_close()


def _wait_until_ready(web_ui: ServedWebUi) -> None:
    deadline = time.monotonic() + _START_SECONDS
    while time.monotonic() < deadline:
        assert web_ui.process.poll() is None, (web_ui.home / "serve.log").read_text()
        try:
            httpx.get(f"{web_ui.url}/health", timeout=2).raise_for_status()
        except httpx.HTTPError:
            time.sleep(0.05)
        else:
            return
    pytest.fail(f"The gateway did not start:\n{(web_ui.home / 'serve.log').read_text()}")
