"""What the settings page gets when ``settings.toml`` was broken under a running gateway."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.core.config import get_hachi_paths
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app


@pytest.fixture
def client(isolated_hachi_home: Path) -> TestClient:
    """Return a client for a gateway whose settings file has a cap of -1."""
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("[limits]\nmax_turn_cost_usd = -1\n", encoding="utf-8")
    runtime = _InProcessGatewayRuntime()
    control_plane = GatewayControlPlane(
        get_config=runtime.get_config, update_limits=runtime.update_limits
    )
    return TestClient(create_gateway_app(control_plane), raise_server_exceptions=False)


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_unusable_file_answers_with_the_file_and_the_key(client: TestClient, method: str) -> None:
    """BB-373: the page showed a cap of -1, and saving another cap kept it."""
    path = "/config" if method == "GET" else "/config/limits"

    response = client.request(method, path, json=None if method == "GET" else {"daily_cap_usd": 5})

    assert response.status_code == 500
    assert response.json()["code"] == "invalid_settings"
    assert str(get_hachi_paths().global_config_toml) in response.json()["message"]
    assert "limits.max_turn_cost_usd" in response.json()["message"]
    assert "-1" in get_hachi_paths().global_config_toml.read_text(encoding="utf-8")
