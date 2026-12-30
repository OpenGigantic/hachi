"""`hachi serve --no-require-key` in an empty home, as the desktop app starts it."""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

_TOKEN = "token-of-the-test"
_START_SECONDS = 60


@pytest.fixture(autouse=True)
def _new_computer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Start with an empty home that has no key, no Ollama, and no keyring."""
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path))
    for name in ("CONFIG", "DATA", "STATE", "CACHE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:1")
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.fail.Keyring")
    monkeypatch.setenv("HACHI_GATEWAY_API_TOKEN", _TOKEN)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextmanager
def _serve(port: int, *options: str) -> Iterator[subprocess.Popen[str]]:
    command = [sys.executable, "-m", "hachi.cli.main", "serve", "--port", str(port), *options]
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    )
    try:
        yield process
    finally:
        process.kill()
        process.wait()


def _wait_for_health(process: subprocess.Popen[str], base_url: str) -> None:
    deadline = time.monotonic() + _START_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            pytest.fail(f"The gateway stopped early:\n{process.communicate()[0]}")
        try:
            httpx.get(f"{base_url}/health", timeout=2).raise_for_status()
        except httpx.HTTPError:
            time.sleep(0.05)
        else:
            return
    pytest.fail("The gateway did not answer in time")


def test_serve_starts_without_a_key_so_the_web_ui_can_ask_for_it() -> None:
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    with _serve(port, "--no-require-key") as process:
        _wait_for_health(process, base_url)

        setup = httpx.get(f"{base_url}/setup", headers={"Authorization": f"Bearer {_TOKEN}"})
        readiness = httpx.get(f"{base_url}/readiness")

    assert setup.status_code == 200
    assert setup.json()["needs_setup"] is True
    assert readiness.status_code == 503
    assert readiness.json()["blockers"] == ["provider_configured"]


def test_serve_still_stops_without_a_key_by_default() -> None:
    with _serve(_free_port()) as process:
        output, _ = process.communicate(timeout=_START_SECONDS)

    assert process.returncode == 1
    assert "API key missing" in output
