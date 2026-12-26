#!/usr/bin/env python3
"""Hold a conversation with an installed Hachi, with the newest dependencies it allows.

The tests run with the versions in ``uv.lock``, but a person who installs Hachi gets the
newest ones that its metadata allows, so a new release of a dependency can break every
installation while the tests pass (BB-405). This asks a question through each model
protocol, of a server on this machine that stands in for the provider.

Usage:
    uv build
    uv run --no-project --isolated --with dist/*.whl python scripts/smoke_installed.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ANSWER = "The installed Hachi works."
PROVIDERS = {"anthropic": "", "ollama": "/v1"}
TIMEOUT_SECONDS = 120


class _ModelHandler(BaseHTTPRequestHandler):
    """Gives the same answer to every question."""

    def do_POST(self) -> None:
        """Answer in the protocol that the address belongs to."""
        self.rfile.read(int(self.headers["Content-Length"]))
        events = _anthropic_events() if self.path.endswith("/messages") else _openai_events()
        body = "".join(events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Keep the server quiet."""


def _anthropic_events() -> list[str]:
    message = {
        "id": "m1",
        "type": "message",
        "role": "assistant",
        "model": "a-model",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    text = {"type": "text", "text": ""}
    end = {"stop_reason": "end_turn", "stop_sequence": None}
    events: list[dict[str, object]] = [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": text},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": ANSWER},
        },
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": end, "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    ]
    return [f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events]


def _openai_events() -> list[str]:
    chunk = {
        "id": "c1",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {"content": ANSWER}, "finish_reason": "stop"}],
    }
    return [f"data: {json.dumps(chunk)}\n\n", "data: [DONE]\n\n"]


def ask(hachi: str, provider: str, address: str) -> str | None:
    """Ask the installed Hachi one question in a new, empty home.

    Args:
        hachi: The path of the installed command.
        provider: The provider kind to set up.
        address: The model server's address.

    Returns:
        What went wrong, or None if the answer arrived.
    """
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        config = Path(home, "config", "hachi")
        env = {
            **{name: value for name, value in os.environ.items() if not name.endswith("_KEY")},
            "HOME": home,
            "XDG_CONFIG_HOME": str(Path(home, "config")),
            "XDG_DATA_HOME": str(Path(home, "data")),
            "XDG_STATE_HOME": str(Path(home, "state")),
            "XDG_CACHE_HOME": str(Path(home, "cache")),
            "HACHI_SECRET_STORE": "dotenv",
            "HACHI_DISABLE_DOTENV_AUTOLOAD": "1",
            "SMOKE_KEY": "a-key",
        }
        config.mkdir(parents=True)
        (config / "settings.toml").write_text(
            f'[provider]\nkind = "{provider}"\nmodel = "a-model"\n'
            f'base_url = "{address}"\napi_key_env = "SMOKE_KEY"\n',
            encoding="utf-8",
        )
        try:
            done = subprocess.run(
                [hachi, "run", "Do you work?"],
                env=env,
                cwd=home,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return f"no answer after {TIMEOUT_SECONDS} seconds"
    if done.returncode == 0 and ANSWER in done.stdout:
        return None
    return f"exit code {done.returncode}\n{done.stdout}\n{done.stderr}"


def main() -> int:
    """Check each protocol, and return 1 if one of them fails."""
    hachi = shutil.which("hachi")
    if hachi is None:
        print("smoke_installed: hachi isn't installed in this environment", file=sys.stderr)
        return 1
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ModelHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    failed = False
    for provider, path in PROVIDERS.items():
        problem = ask(hachi, provider, f"http://127.0.0.1:{server.server_port}{path}")
        print(f"{provider}: {'FAILED, ' + problem if problem else 'ok'}")
        failed = failed or problem is not None
    server.shutdown()
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
