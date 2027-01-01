"""`hachi gateway` as a process of its own, with the web UI and without it."""

from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from hachi.cli import frontend_build

_TOKEN = "token-of-the-test"
_START_SECONDS = 60


@pytest.fixture(autouse=True)
def _ready_home(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the process an empty home, a provider key, and a gateway token."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key-of-the-test")
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.fail.Keyring")
    monkeypatch.setenv("HACHI_GATEWAY_API_TOKEN", _TOKEN)


@pytest.fixture
def web_ui_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run a copy of Hachi that has a small web UI, as an installed one does, and return its page.

    The page can't be in the start folder, because Hachi doesn't serve a page from there (BB-1083).
    """
    source = Path(frontend_build.__file__).parents[1]
    package = tmp_path / "installed" / "hachi"
    shutil.copytree(source, package, ignore=shutil.ignore_patterns("__pycache__", "dist"))
    page = "<!doctype html><title>Hachi</title>"
    dist = package / "webui" / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(page, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(package.parent))
    monkeypatch.chdir(tmp_path)
    return page


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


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


@contextmanager
def _gateway(*options: str) -> Iterator[str]:
    """Run `hachi gateway` as the background service does, and yield its address."""
    port = _free_port()
    process = subprocess.Popen(
        [sys.executable, "-m", "hachi", "gateway", "--port", str(port), "--runtime", *options],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_for_health(process, base_url)
        yield base_url
    finally:
        process.kill()
        process.wait()


def test_the_web_ui_is_public_and_the_api_needs_the_token(web_ui_page: str) -> None:
    with _gateway("--web-ui") as base_url:
        page = httpx.get(base_url)
        signed_in = httpx.get(
            f"{base_url}/capabilities", headers={"Authorization": f"Bearer {_TOKEN}"}
        )
        signed_out = httpx.get(f"{base_url}/capabilities")

    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert page.text == web_ui_page
    assert signed_in.status_code == 200
    assert signed_out.status_code == 401


@pytest.mark.usefixtures("web_ui_page")
def test_the_gateway_serves_only_the_api_by_default() -> None:
    with _gateway() as base_url:
        root = httpx.get(base_url)

    assert root.status_code == 200
    assert root.json()["service"] == "Hachi Gateway"
