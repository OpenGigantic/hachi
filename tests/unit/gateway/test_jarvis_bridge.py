"""Tests for the bridge between the gateway and the macOS Jarvis helper."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TestClient:
    """Return a client for a gateway that runs on macOS and has no helper installed."""
    monkeypatch.setattr("hachi.gateway.jarvis_bridge.sys.platform", "darwin")
    monkeypatch.chdir(tmp_path)
    return TestClient(create_gateway_app(GatewayControlPlane(), allow_unauthenticated=True))


class FakeHelper:
    """Stands in for the helper process: records its arguments and prints a reply."""

    def __init__(self, reply: dict[str, object]) -> None:
        self.reply = reply
        self.calls: list[list[str]] = []

    def run(self, command: list[str], **_options: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(command[1:])
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(self.reply), stderr="")


def _install_fake_helper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reply: dict[str, object]
) -> FakeHelper:
    binary = tmp_path / "hachi-jarvis"
    binary.write_text("", encoding="utf-8")
    binary.chmod(0o755)
    helper = FakeHelper(reply)
    monkeypatch.setenv("HACHI_JARVIS_BIN", str(binary))
    monkeypatch.setattr("hachi.gateway.jarvis_bridge.subprocess.run", helper.run)
    return helper


_ONLY_INPUT_MONITORING_MISSING: dict[str, object] = {
    "platform": "darwin",
    "screen_recording": True,
    "accessibility": True,
    "input_monitoring": False,
    "microphone_available": True,
    "all_required_granted": False,
}


def test_status_reports_the_input_monitoring_permission(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """BB-1491: the helper requires Input Monitoring, so the status has to include it."""
    _install_fake_helper(monkeypatch, tmp_path, {"permissions": _ONLY_INPUT_MONITORING_MISSING})

    permissions = client.get("/jarvis/status").json()["permissions"]

    assert permissions == _ONLY_INPUT_MONITORING_MISSING


def test_permissions_route_opens_the_input_monitoring_settings(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """BB-1491: setup needs a way to the Input Monitoring pane."""
    helper = _install_fake_helper(monkeypatch, tmp_path, _ONLY_INPUT_MONITORING_MISSING)

    reply = client.post(
        "/jarvis/permissions",
        json={"request_prompt": False, "open_settings": "input_monitoring"},
    )

    assert reply.status_code == 200
    assert reply.json() == _ONLY_INPUT_MONITORING_MISSING
    assert helper.calls == [["permissions", "--open-settings", "input_monitoring"]]


def _add_release(home: Path, name: str) -> None:
    """Add an empty archive, so that an install reads its name and then stops."""
    releases = home / ".local" / "share" / "hachi" / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    with tarfile.open(releases / name, "w:gz"):
        pass


@pytest.mark.parametrize(
    ("versions", "newest"),
    [
        (["1.9.1", "1.47.2", "1.10.0"], "1.47.2"),
        (["1.47.2", "1.47.10"], "1.47.10"),
        (["2.0", "1.47.2"], "2.0"),
        (["nightly", "1.1.0"], "1.1.0"),
    ],
)
def test_install_uses_the_newest_local_release(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    versions: list[str],
    newest: str,
) -> None:
    """BB-1492: versions compare as numbers, so 1.47.2 is newer than 1.9.1."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for version in versions:
        _add_release(tmp_path, f"hachi-desktop-helper-v{version}-macos-arm64.tar.gz")

    events = client.post("/jarvis/install/stream", json={}).text

    assert f"Using verified local package hachi-desktop-helper-v{newest}-macos" in events


def _helper_archive() -> bytes:
    """Return an archive with a helper app whose program is one line of text."""
    program = b"#!/bin/sh\n"
    member = tarfile.TarInfo("Hachi Desktop Helper.app/Contents/MacOS/hachi-jarvis")
    member.size = len(program)
    member.mode = 0o755
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        archive.addfile(member, io.BytesIO(program))
    return buffer.getvalue()


@pytest.fixture
def release_server() -> Iterator[str]:
    """Serve the archive at /helper, a redirect to it at /latest, and nothing else."""
    archive = _helper_archive()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/latest":
                self.send_response(302)
                self.send_header("Location", "/helper")
                self.end_headers()
            elif self.path == "/helper":
                self.send_response(200)
                self.send_header("Content-Length", str(len(archive)))
                self.end_headers()
                self.wfile.write(archive)
            else:
                self.send_error(404)

        def log_message(self, format: str, *args: object) -> None:
            """Keep the test output free of request lines."""

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


def _install_from(client: TestClient, archive_url: str) -> list[dict[str, object]]:
    reply = client.post("/jarvis/install/stream", json={"archive_url": archive_url})
    lines = [line for line in reply.text.splitlines() if line.startswith("data: ")]
    return [json.loads(line.removeprefix("data: ")) for line in lines]


@pytest.mark.skipif(sys.platform == "win32", reason="the install creates a symbolic link")
def test_install_downloads_the_helper_and_reports_each_stage(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    release_server: str,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    helper = FakeHelper({})
    monkeypatch.setattr("hachi.gateway.jarvis_bridge.subprocess.run", helper.run)

    events = _install_from(client, f"{release_server}/latest")

    assert [(event["event"], event["stage"], event["percent"]) for event in events] == [
        ("progress", "locate", 12),
        ("progress", "download", 22),
        ("progress", "download", 68),
        ("progress", "extract", 76),
        ("progress", "verify", 92),
        ("complete", "installed", 100),
    ]
    assert events[2]["message"] == "Downloaded 0.0 MB of 0.0 MB."
    assert events[-1]["source"] == f"{release_server}/latest"
    program = Path(str(events[-1]["binary_path"]))
    assert program.read_bytes() == b"#!/bin/sh\n"
    assert (tmp_path / ".local" / "bin" / "hachi-jarvis").resolve() == program.resolve()
    manifest = json.loads((program.parents[3] / "jarvis-manifest.json").read_text("utf-8"))
    assert manifest["version"] == events[-1]["version"]
    assert helper.calls == [["status"], ["service", "install"]]


def test_install_reports_a_missing_release(client: TestClient, release_server: str) -> None:
    events = _install_from(client, f"{release_server}/missing")

    assert events[-1]["event"] == "error"
    assert "404" in str(events[-1]["message"])


@pytest.mark.parametrize("url", ["file:///etc/hosts", "ftp://example.com/helper.tar.gz", "helper"])
def test_install_refuses_an_address_that_is_not_on_the_web(client: TestClient, url: str) -> None:
    events = _install_from(client, url)

    assert events[-1]["event"] == "error"
    assert events[-1]["message"] == "The archive URL must start with https:// or http://."


class FakeDownload:
    """Stands in for the helper's download process."""

    def __init__(self, lines: str, *, exit_code: int, error: str = "") -> None:
        self.stdout = io.StringIO(lines)
        self.stderr = io.StringIO(error)
        self.exit_code = exit_code

    def wait(self, timeout: float) -> int:
        return self.exit_code

    def poll(self) -> int:
        return self.exit_code


def test_model_download_passes_on_progress_and_says_why_it_failed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_fake_helper(monkeypatch, tmp_path, {})
    download = FakeDownload(
        '{"event": "progress", "percent": 5}\nnot json\n\n', exit_code=1, error="disk full\n"
    )
    monkeypatch.setattr("hachi.gateway.jarvis_bridge.subprocess.Popen", lambda *_a, **_k: download)

    reply = client.post("/jarvis/models/pull/stream", json={"model_id": "a/model"})

    events = [json.loads(line[6:]) for line in reply.text.splitlines() if line]
    assert events == [
        {"event": "progress", "percent": 5},
        {"event": "error", "error": "disk full"},
    ]
