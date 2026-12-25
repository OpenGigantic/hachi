"""``PUT /config/limits`` saves a cap only when it can be enforced (BB-1348)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.core.config import load_effective_config
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app


@pytest.fixture
def client(isolated_hachi_home: Path) -> Iterator[TestClient]:
    control_plane = GatewayControlPlane(update_limits=_InProcessGatewayRuntime().update_limits)
    with TestClient(create_gateway_app(control_plane), raise_server_exceptions=False) as http:
        assert _put(http, '{"per_task_cap_usd": 1.0, "daily_cap_usd": 5.0}').status_code == 200
        yield http


def _put(client: TestClient, body: str):  # noqa: ANN202 - httpx or httpx2, whichever is installed
    # Python's json module accepts Infinity and NaN, so a client can send them.
    return client.put("/config/limits", content=body, headers={"Content-Type": "application/json"})


@pytest.mark.parametrize("field", ["per_task_cap_usd", "daily_cap_usd"])
@pytest.mark.parametrize("value", ["Infinity", "-Infinity", "NaN", "1e999", "-1", "-0.01"])
def test_a_cap_that_cannot_be_enforced_is_rejected(
    client: TestClient, field: str, value: str
) -> None:
    """BB-1348: these answered 200 and left no cap at all."""
    response = _put(client, f'{{"{field}": {value}}}')

    assert response.status_code == 400
    assert response.json()["code"] == "protocol_error"
    assert field in response.json()["message"]
    limits = load_effective_config().limits
    assert (limits.max_turn_cost_usd, limits.max_daily_cost_usd) == (1.0, 5.0)


def test_one_bad_cap_saves_neither(client: TestClient) -> None:
    assert _put(client, '{"per_task_cap_usd": 2.0, "daily_cap_usd": -1}').status_code == 400
    assert load_effective_config().limits.max_turn_cost_usd == 1.0


def test_zero_clears_a_cap(client: TestClient) -> None:
    assert _put(client, '{"per_task_cap_usd": 0, "daily_cap_usd": 0}').status_code == 200
    limits = load_effective_config().limits
    assert (limits.max_turn_cost_usd, limits.max_daily_cost_usd) == (None, None)


def test_a_missing_or_null_cap_is_kept(client: TestClient) -> None:
    assert _put(client, '{"per_task_cap_usd": null}').status_code == 200
    limits = load_effective_config().limits
    assert (limits.max_turn_cost_usd, limits.max_daily_cost_usd) == (1.0, 5.0)
