"""Tests for the macOS Jarvis companion gateway routes and binary bridge."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app
from hachi.gateway.schemas.jarvis import (
    JarvisInstallResponse,
    JarvisLocalModelStatus,
    JarvisPermissionsStatus,
    JarvisPreviewResponse,
    JarvisStatusResponse,
)


def _make_client() -> TestClient:
    cp = GatewayControlPlane()
    app = create_gateway_app(cp, allow_unauthenticated=True)
    return TestClient(app)


def test_jarvis_status_returns_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    expected = JarvisStatusResponse(
        supported=True,
        platform="darwin",
        installed=True,
        binary_path="/Users/test/.local/bin/hachi-jarvis",
        helper_installed=True,
        version="1.1.0",
        permissions=JarvisPermissionsStatus(
            platform="darwin",
            screen_recording=True,
            accessibility=True,
            microphone_available=True,
            all_required_granted=True,
        ),
        local_model=JarvisLocalModelStatus(
            model_id="mlx-community/Qwen3.5-9B-4bit",
            installed=True,
            cache_path="/Users/test/.cache/huggingface/hub/models--mlx-community--Qwen3.5-9B-4bit",
            size_mb=5300.3,
        ),
    )
    monkeypatch.setattr("hachi.gateway.routes.jarvis.get_jarvis_status", lambda: expected)
    client = _make_client()
    resp = client.get("/jarvis/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["supported"] is True
    assert body["installed"] is True
    assert body["permissions"]["all_required_granted"] is True
    assert body["local_model"]["installed"] is True


def test_jarvis_install_rejects_unknown_fields() -> None:
    client = _make_client()
    resp = client.post("/jarvis/install", json={"unexpected": True})
    assert resp.status_code == 422


def test_jarvis_install_and_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "hachi.gateway.routes.jarvis.install_jarvis_binary",
        lambda **_kwargs: JarvisInstallResponse(
            ok=True,
            installed=True,
            binary_path="/tmp/hachi-jarvis",
            version="1.1.0",
            source="local:test.tar.gz",
            detail="Jarvis is installed and ready for setup.",
        ),
    )

    def _fake_stream(**_kwargs: Any) -> Any:
        yield {"event": "progress", "stage": "download", "percent": 50, "message": "Downloading."}
        yield {"event": "complete", "stage": "installed", "percent": 100, "message": "Installed."}

    monkeypatch.setattr("hachi.gateway.routes.jarvis.iter_install_events", _fake_stream)
    client = _make_client()

    resp = client.post("/jarvis/install", json={"version": "1.1.0"})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True

    stream = client.post("/jarvis/install/stream", json={"version": "1.1.0"})
    assert stream.status_code == 200
    assert "text/event-stream" in stream.headers["content-type"]
    assert '"percent": 50' in stream.text
    assert '"event": "complete"' in stream.text


def test_jarvis_permissions_and_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "hachi.gateway.routes.jarvis.request_jarvis_permissions",
        lambda **_kwargs: JarvisPermissionsStatus(
            platform="darwin",
            screen_recording=True,
            accessibility=False,
            microphone_available=True,
            all_required_granted=False,
        ),
    )
    monkeypatch.setattr(
        "hachi.gateway.routes.jarvis.run_jarvis_preview",
        lambda **_kwargs: JarvisPreviewResponse(ok=True, duration_s=3.0, detail=""),
    )
    client = _make_client()

    p_resp = client.post(
        "/jarvis/permissions",
        json={"request_prompt": True, "open_settings": "accessibility"},
    )
    assert p_resp.status_code == 200
    assert p_resp.json()["screen_recording"] is True
    assert p_resp.json()["accessibility"] is False

    h_resp = client.post("/jarvis/preview-hud", json={"seconds": 3.0})
    assert h_resp.status_code == 200
    assert h_resp.json()["ok"] is True
    assert h_resp.json()["duration_s"] == 3.0
