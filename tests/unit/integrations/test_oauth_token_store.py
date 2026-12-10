"""A stored OAuth token that isn't valid JSON reads as absent and is logged."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from hachi.integrations.oauth_flow import OAuthTokenStore

if TYPE_CHECKING:
    import pytest


class _MemorySecretStore:
    def __init__(self, items: dict[str, str]) -> None:
        self.items = items

    def get(self, name: str) -> str | None:
        return self.items.get(name)

    def set(self, name: str, value: str, metadata: object = None) -> None:
        self.items[name] = value

    def delete(self, name: str) -> None:
        self.items.pop(name, None)

    def list_metadata(self) -> list[Any]:
        return []

    def healthcheck(self) -> dict[str, str]:
        return {"status": "ok"}


def test_a_corrupt_token_reads_as_absent_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    store = OAuthTokenStore(_MemorySecretStore({"oauth2.slack": "{not json"}))

    with caplog.at_level(logging.WARNING, logger="hachi.integrations.oauth_flow._stores"):
        assert store.load("slack") is None

    assert [r.getMessage() for r in caplog.records] == [
        "Stored OAuth token for connector=slack is not valid JSON"
    ]


def test_a_token_that_isnt_an_object_reads_as_absent() -> None:
    store = OAuthTokenStore(_MemorySecretStore({"oauth2.slack": "[1, 2]"}))

    assert store.load("slack") is None
    assert not store.is_connected("slack")
