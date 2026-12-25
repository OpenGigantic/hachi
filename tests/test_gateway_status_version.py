"""Tests for the GET /status gateway version descriptor."""

from __future__ import annotations

from importlib.metadata import version as pkg_version

from fastapi.testclient import TestClient

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app


def test_get_status_reports_installed_hachi_version() -> None:
    """GET /status returns the installed hachi-og package version."""
    app = create_gateway_app(GatewayControlPlane(), auth_token="status-token")
    with TestClient(app) as client:
        resp = client.get("/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["service"] == "Hachi Gateway"
    assert body["version"] == pkg_version("hachi-og")
    assert body["version"] != "1.0.0"
