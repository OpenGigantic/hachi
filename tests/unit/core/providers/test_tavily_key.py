"""A search uses the Tavily key that is saved now, also in a chat that already searched."""

from __future__ import annotations

import sys
from types import ModuleType
from typing import Any

import pytest

from hachi.core.providers.tavily_provider import TavilySearchProvider

SAVED = "apikey.tavily.tavily_api_key"


@pytest.fixture
def used_keys(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The key of each search that reached the Tavily package."""
    used: list[str] = []

    class _Client:
        def __init__(self, api_key: str) -> None:
            self._api_key = api_key

        def search(self, _query: str, **_options: object) -> dict[str, Any]:
            used.append(self._api_key)
            return {"results": []}

    package = ModuleType("tavily")
    package.__dict__["TavilyClient"] = _Client
    monkeypatch.setitem(sys.modules, "tavily", package)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    return used


def test_a_replaced_key_is_used_from_the_next_search(used_keys: list[str]) -> None:
    """BB-634: every open chat but one went on with the old key."""
    store = {SAVED: "key-1"}
    provider = TavilySearchProvider(secret_store=store)
    provider.search("one")

    store[SAVED] = "key-2"
    provider.search("two")

    assert used_keys == ["key-1", "key-2"]


def test_a_deleted_key_is_not_used_again(used_keys: list[str]) -> None:
    """BB-634: a chat that had searched before kept the deleted key until it was closed."""
    store = {SAVED: "key-1"}
    provider = TavilySearchProvider(secret_store=store)
    provider.search("one")

    del store[SAVED]
    with pytest.raises(RuntimeError, match="not configured"):
        provider.search("two")

    assert used_keys == ["key-1"]
