"""Offline unit tests for WebRouterSearchProvider (#729)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from hachi.core.config import ResolvedConfig, SearchSettings
from hachi.core.llm import Capability
from hachi.core.providers.registry import ProviderRegistry
from hachi.core.providers.search import SearchProvider
from hachi.core.providers.webrouter_provider import WebRouterSearchProvider


class TestWebRouterSearchProvider:
    """Offline tests covering keyless initialization, search, extract, and registry wiring."""

    def test_conforms_to_search_provider_protocol_and_capabilities(self) -> None:
        provider = WebRouterSearchProvider()
        assert isinstance(provider, SearchProvider)
        assert provider.name == "webrouter"
        assert provider.capabilities() == {Capability.WEB_SEARCH}

    def test_crawl_raises_not_implemented(self) -> None:
        provider = WebRouterSearchProvider()
        with pytest.raises(NotImplementedError):
            provider.crawl("https://example.com")

    def test_missing_sdk_raises_install_hint(self) -> None:
        provider = WebRouterSearchProvider()
        with patch(
            "hachi.core.providers.webrouter_provider._try_import_webrouter",
            return_value=None,
        ):
            with pytest.raises(RuntimeError, match=r"hachi-og\[webrouter\]"):
                provider.search("latest python release")

    def test_client_initialized_with_use_environment_false(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TAVILY_API_KEY", "fake-tavily-key")
        monkeypatch.setenv("EXA_API_KEY", "fake-exa-key")
        monkeypatch.setenv("NIMBLE_API_KEY", "fake-nimble-key")

        mock_client = MagicMock()
        mock_client.search.return_value = SimpleNamespace(results=[])
        mock_module = MagicMock()
        mock_module.WebRouter.return_value = mock_client

        provider = WebRouterSearchProvider()
        with patch(
            "hachi.core.providers.webrouter_provider._try_import_webrouter",
            return_value=mock_module,
        ):
            provider.search("python 3.14", limit=3)

        mock_module.WebRouter.assert_called_once_with(use_environment=False)

    def test_search_maps_results_and_score(self) -> None:
        mock_client = MagicMock()
        mock_client.search.return_value = SimpleNamespace(
            results=[
                SimpleNamespace(
                    title="Python Releases",
                    url="https://www.python.org/downloads/",
                    description="Latest Python downloads.",
                    score=0.92,
                ),
                {
                    "title": "Fallback Content",
                    "url": "https://example.com/py",
                    "content": "Snippet from content field.",
                },
            ]
        )
        mock_module = MagicMock()
        mock_module.WebRouter.return_value = mock_client

        provider = WebRouterSearchProvider()
        with patch(
            "hachi.core.providers.webrouter_provider._try_import_webrouter",
            return_value=mock_module,
        ):
            results = provider.search("latest python release", limit=2)

        assert len(results) == 2
        assert results[0].title == "Python Releases"
        assert results[0].url == "https://www.python.org/downloads/"
        assert results[0].snippet == "Latest Python downloads."
        assert results[0].score == pytest.approx(0.92)
        assert results[1].snippet == "Snippet from content field."
        assert results[1].score is None
        mock_client.search.assert_called_once_with("latest python release", max_results=2)

    def test_extract_maps_markdown_document_and_empty_fallback(self) -> None:
        mock_client = MagicMock()
        mock_client.extract.side_effect = [
            SimpleNamespace(
                documents=[
                    SimpleNamespace(
                        url="https://www.python.org/downloads/",
                        content="# Downloads\nPython info.",
                        title="Download Python",
                    )
                ]
            ),
            SimpleNamespace(documents=[]),
        ]
        mock_module = MagicMock()
        mock_module.WebRouter.return_value = mock_client

        provider = WebRouterSearchProvider()
        with patch(
            "hachi.core.providers.webrouter_provider._try_import_webrouter",
            return_value=mock_module,
        ):
            extracted = provider.extract("https://www.python.org/downloads/")
            empty = provider.extract("https://example.com/empty")

        assert extracted.url == "https://www.python.org/downloads/"
        assert extracted.content == "# Downloads\nPython info."
        assert extracted.title == "Download Python"
        assert empty.url == "https://example.com/empty"
        assert empty.content == ""
        assert empty.title is None
        assert mock_client.extract.call_args_list[0].kwargs == {"format": "markdown"}

    def test_health_returns_snapshot(self) -> None:
        provider = WebRouterSearchProvider()
        snapshot: Any = provider.health()
        assert snapshot.provider == "webrouter"


class TestWebRouterRegistryRegistration:
    """ProviderRegistry.from_config registers WebRouter only when opted in."""

    def test_registers_webrouter_only_when_configured(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)

        cfg = ResolvedConfig(search=SearchSettings(provider="webrouter"))
        reg = ProviderRegistry.from_config(cfg)
        search_provider = reg.get_search()
        assert isinstance(search_provider, WebRouterSearchProvider)

    def test_does_not_register_webrouter_by_default(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)

        cfg = ResolvedConfig()
        reg = ProviderRegistry.from_config(cfg)
        assert reg.get_search() is None

    def test_does_not_register_webrouter_when_tavily_configured(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)

        cfg = ResolvedConfig(search=SearchSettings(provider="tavily"))
        reg = ProviderRegistry.from_config(cfg)
        search_provider = reg.get_search()
        assert search_provider is not None
        assert search_provider.name == "tavily"
