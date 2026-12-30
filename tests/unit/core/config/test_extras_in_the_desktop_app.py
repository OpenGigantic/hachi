"""BB-1483: the desktop app can't take an extra, so it doesn't suggest a command that adds one."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from desktop.scripts.bundle_runtime import mark_runtime
from hachi.core.agent import ToolRegistry
from hachi.core.config import MemorySettings
from hachi.core.llm import ToolCall
from hachi.core.memory import describe_backend
from hachi.core.obs import metrics
from hachi.core.providers.tavily_provider import TavilySearchProvider
from hachi.core.providers.webrouter_provider import WebRouterSearchProvider
from hachi.tools.browser_tools import register_browser_tools
from hachi.tools.presentation_tools import register_presentation_tools

_PACKAGES = (
    "opentelemetry.exporter.otlp.proto.http.metric_exporter",
    "playwright.sync_api",
    "pptx",
    "sqlite_vec",
    "tavily",
    "web_router",
)


def _open_a_page() -> str:
    registry = ToolRegistry()
    controller = register_browser_tools(registry)
    try:
        address = {"url": "https://93.184.215.14/"}
        return str(registry.execute(ToolCall(id="1", name="browse_web", input=address)))
    finally:
        controller.close()


def _make_a_presentation() -> str:
    registry = ToolRegistry()
    register_presentation_tools(registry)
    slides = {"title": "Bees", "slides": [{"heading": "Bees", "bullets": ["They fly."]}]}
    return str(registry.execute(ToolCall(id="1", name="generate_presentation", input=slides)))


def _search(provider: TavilySearchProvider | WebRouterSearchProvider) -> str:
    with pytest.raises(RuntimeError) as raised:
        provider.search("bees")
    return str(raised.value)


#: How to make Hachi say that an extra is missing.
_MESSAGES: dict[str, Callable[[], object]] = {
    "browser": _open_a_page,
    "memory": lambda: describe_backend(MemorySettings(backend="sqlite")),
    "presentations": _make_a_presentation,
    "search": lambda: _search(TavilySearchProvider()),
    "webrouter": lambda: _search(WebRouterSearchProvider()),
    "observability": lambda: metrics.setup_from_config("otlp"),
}


def _read(name: str, caplog: pytest.LogCaptureFixture) -> str:
    with caplog.at_level(logging.WARNING):
        return f"{_MESSAGES[name]()} {caplog.text}"


@pytest.fixture(autouse=True)
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run in a Python environment of its own, without the packages of any extra."""
    for package in _PACKAGES:
        monkeypatch.setitem(sys.modules, package, None)
    root = tmp_path / "python"
    root.mkdir()
    monkeypatch.setattr(sys, "prefix", str(root))
    return root


@pytest.mark.parametrize("name", _MESSAGES)
def test_the_app_points_to_hachi_for_the_command_line(
    name: str, runtime: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mark_runtime(runtime)

    message = _read(name, caplog)

    assert "The desktop app doesn't include this feature" in message
    assert f"uv tool install 'hachi-og[{name}]'" in message
    assert "pip install" not in message
    assert "{" not in message


@pytest.mark.parametrize("name", _MESSAGES)
def test_a_tool_installation_gets_its_own_command(
    name: str, runtime: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (runtime / "uv-receipt.toml").touch()

    message = _read(name, caplog)

    assert f"uv tool install 'hachi-og[{name}]'" in message
    assert "pip install" not in message
    assert "desktop app" not in message
