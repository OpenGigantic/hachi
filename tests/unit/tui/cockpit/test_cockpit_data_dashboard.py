"""Tests for the dashboard snapshot CockpitData builds from a live gateway."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from hachi.client.gateway import GatewayClient
from hachi.tui.cockpit.data import CockpitData

_RESPONSES: dict[str, object] = {
    "/jobs/active": [{"id": "job-1", "kind": "skill", "status": "running"}],
    "/approvals": {"pending": [{"request_id": "req-1", "tool": "write_file"}]},
    "/sessions": [{"session_id": "sess-1", "started_at": "2026-12-08T10:00:00Z"}],
}


@pytest.fixture
def live_data(monkeypatch: pytest.MonkeyPatch) -> CockpitData:
    """Return CockpitData on a GatewayClient whose network answers from ``_RESPONSES``."""

    def _handle(request: httpx.Request) -> httpx.Response:
        if request.url.path in _RESPONSES:
            return httpx.Response(200, json=_RESPONSES[request.url.path], request=request)
        return httpx.Response(404, json={"detail": "not served"}, request=request)

    transport = httpx.MockTransport(_handle)
    real_client = httpx.Client

    def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _fake_client)
    return CockpitData(GatewayClient("http://gateway.test"))


def test_a_live_dashboard_holds_tuples_like_the_placeholder(live_data: CockpitData) -> None:
    """BB-182: the live snapshot is as immutable and hashable as the placeholder one."""
    snapshot = live_data.dashboard()
    assert [len(snapshot.active_jobs), len(snapshot.pending_approvals)] == [1, 1]
    assert len(snapshot.recent_sessions) == 1
    assert isinstance(snapshot.active_jobs, tuple)
    assert isinstance(snapshot.pending_approvals, tuple)
    assert isinstance(snapshot.recent_sessions, tuple)
    assert hash(snapshot) == hash(snapshot)
