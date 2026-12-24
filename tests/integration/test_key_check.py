"""The setup wizard in the web UI asks the provider whether a typed Claude key works."""

from __future__ import annotations

import pytest

from hachi.gateway import provider_admin
from tests.integration.gateway_restarts import run_gateway


@pytest.mark.usefixtures("decoy")
def test_the_check_tells_a_refused_key_from_a_good_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-636: the page reads the refusal from the answer, whose status is always 200."""
    asked: list[str] = []

    def _answer(
        url: str, _timeout: float, headers: dict[str, str], **_options: object
    ) -> tuple[int, bytes]:
        asked.append(url)
        return (200 if headers["x-api-key"] == "good" else 401), b'{"data": []}'

    monkeypatch.setattr(
        "hachi.gateway._net_guard.socket.getaddrinfo",
        lambda *_args, **_options: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    monkeypatch.setattr(provider_admin, "_get_capped", _answer)

    with run_gateway() as gateway:
        good, refused = (
            gateway.http.post("/config/providers/probe", json={"kind": "anthropic", "api_key": key})
            for key in ("good", "refused")
        )

    assert asked == ["https://api.anthropic.com/v1/models"] * 2
    assert (good.status_code, good.json()["ok"]) == (200, True)
    assert refused.json() == {"ok": False, "detail": "HTTP 401", "models": []}
