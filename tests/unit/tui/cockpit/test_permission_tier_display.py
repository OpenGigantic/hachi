"""Tests for what the cockpit says about the permission tier (BB-1427, BB-372)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from textual.app import App, ComposeResult
from textual.screen import Screen
from textual.widgets import Static

from hachi.client.gateway import GatewayClient
from hachi.tui.cockpit.data import CockpitData
from hachi.tui.cockpit.views.governance import GovernanceView
from hachi.tui.cockpit.views.settings import SettingsView

_NOTICE = "settings.toml says guided and device-permissions.og says sandbox."


class _Gateway:
    """A gateway that keeps one tier, and saves a new one unless it is told not to."""

    def __init__(self, tier: str, notice: str | None = None, *, limit: str | None = None) -> None:
        self.permissions: dict[str, Any] = {"tier": tier, "tier_notice": notice}
        self.limit = limit
        self.can_save = True

    def answer(self, request: httpx.Request) -> httpx.Response:
        """Answer one request the way the gateway's config routes do."""
        if request.url.path == "/config/permissions":
            if not self.can_save:
                return httpx.Response(400, json={"detail": "not saved"}, request=request)
            chosen = json.loads(request.content)["permissions"]["tier"]
            self.permissions["tier"] = self.limit or chosen
        if request.url.path.startswith("/config"):
            return httpx.Response(200, json={"permissions": self.permissions}, request=request)
        if request.url.path == "/capabilities":
            github = {"id": "github", "enabled": True, "configured": True}
            return httpx.Response(200, json=[github], request=request)
        return httpx.Response(200, json=[], request=request)


@pytest.fixture
def connect(monkeypatch: pytest.MonkeyPatch) -> Callable[[_Gateway], CockpitData]:
    """Return a function that connects the cockpit's data to a test gateway."""
    real_client = httpx.Client

    def _connect(gateway: _Gateway) -> CockpitData:
        def _client(*args: Any, **kwargs: Any) -> httpx.Client:
            return real_client(*args, **kwargs, transport=httpx.MockTransport(gateway.answer))

        monkeypatch.setattr(httpx, "Client", _client)
        return CockpitData(GatewayClient("http://gateway.test"))

    return _connect


class _Toasts(Screen[None]):
    """A screen that keeps the toasts, like the cockpit's own."""

    def __init__(self) -> None:
        super().__init__()
        self.toasts: list[str] = []

    def compose(self) -> ComposeResult:
        """Yield the two views that show the tier."""
        yield GovernanceView()
        yield SettingsView()

    def notify_toast(self, message: str, glyph: str = "") -> None:
        """Keep one toast."""
        self.toasts.append(message)


def _show(data: CockpitData, *, change: bool = False, pane: int = 0) -> tuple[str, str]:
    """Return the text of both views, and the toasts, after an optional tier change."""

    async def _body() -> tuple[str, str]:
        async with App[None]().run_test(headless=True, size=(200, 120)) as pilot:
            screen = _Toasts()
            await pilot.app.push_screen(screen)
            view = screen.query_one(GovernanceView)
            view.populate(data)
            view.move_selection(pane)
            screen.query_one(SettingsView).populate(data)
            if change:
                view.change_tier()
            await pilot.pause()
            shown = " ".join(str(widget.render()) for widget in screen.query(Static))
            return " ".join(shown.split()), " ".join(screen.toasts)

    return asyncio.run(_body())


def test_both_views_say_when_the_sources_disagree(
    connect: Callable[[_Gateway], CockpitData],
) -> None:
    shown, _toasts = _show(connect(_Gateway("sandbox", _NOTICE)))

    assert shown.count(_NOTICE) == 2


def test_nothing_is_said_when_the_sources_agree(
    connect: Callable[[_Gateway], CockpitData],
) -> None:
    shown, _toasts = _show(connect(_Gateway("sandbox")))

    assert "says" not in shown


def test_a_saved_change_shows_the_new_tier(connect: Callable[[_Gateway], CockpitData]) -> None:
    shown, toasts = _show(connect(_Gateway("sandbox")), change=True)

    assert "tier: guided" in shown
    assert toasts == "tier → guided"


def test_a_change_that_was_not_saved_is_not_reported_as_done(
    connect: Callable[[_Gateway], CockpitData],
) -> None:
    gateway = _Gateway("sandbox")
    gateway.can_save = False

    shown, toasts = _show(connect(gateway), change=True)

    assert "tier: sandbox" in shown
    assert toasts == "tier not changed: the gateway didn't save it"


def test_a_change_that_a_stricter_tier_overrides_says_which_one_applies(
    connect: Callable[[_Gateway], CockpitData],
) -> None:
    _shown, toasts = _show(connect(_Gateway("sandbox", limit="sandbox")), change=True)

    assert toasts == "guided saved, but the stricter tier sandbox applies"


def test_a_tier_that_could_not_be_loaded_is_called_unknown() -> None:
    """Without a gateway, the cockpit used to show guided as if it were in force."""
    shown, _toasts = _show(CockpitData(None))

    assert "The gateway can't be reached, so the tier in force is unknown." in shown


_PERMISSIONS, _APPROVAL_RULES = 0, 2


@pytest.mark.parametrize("pane", [_PERMISSIONS, _APPROVAL_RULES])
@pytest.mark.parametrize(
    ("tier", "asks_first", "never"),
    [
        ("sandbox", "asks first nothing, because no approval", "never change files"),
        ("guided", "asks first other folders and commands", "never use a folder or a command"),
        ("unrestricted", "asks first nothing never", "never use a folder or a command"),
    ],
)
def test_the_rules_shown_are_those_of_the_tier(
    connect: Callable[[_Gateway], CockpitData], tier: str, asks_first: str, never: str, pane: int
) -> None:
    """Every tier used to show the guided tier's rules, with writing and commands turned on."""
    shown, _toasts = _show(connect(_Gateway(tier)), pane=pane)

    assert f"tier: {tier}" in shown
    assert asks_first in shown
    assert never in shown


@pytest.mark.parametrize(
    ("tier", "adds"), [("sandbox", False), ("guided", True), ("unrestricted", True)]
)
def test_the_rules_say_that_the_ask_before_settings_add_to_the_tier(
    connect: Callable[[_Gateway], CockpitData], tier: str, adds: bool
) -> None:
    """BB-1438: in the unrestricted tier, the cockpit said that Hachi asks about nothing."""
    shown, _toasts = _show(connect(_Gateway(tier)))

    assert ("also asks before it sends data out or deletes files" in shown) is adds


@pytest.mark.parametrize(
    ("tier", "warns"), [("sandbox", False), ("guided", False), ("unrestricted", True)]
)
def test_only_the_unrestricted_tier_is_said_to_run_tools_without_approval(
    connect: Callable[[_Gateway], CockpitData], tier: str, warns: bool
) -> None:
    shown, _toasts = _show(connect(_Gateway(tier)))

    assert ("run WITHOUT an approval gate" in shown) is warns


@pytest.mark.parametrize("asks", [True, False])
def test_the_warning_about_missing_approvals_follows_the_ask_before_setting(
    connect: Callable[[_Gateway], CockpitData], asks: bool
) -> None:
    gateway = _Gateway("unrestricted")
    gateway.permissions["ask_before"] = {"network_egress": asks}

    shown, _toasts = _show(connect(gateway))

    assert ("run WITHOUT an approval gate" in shown) is not asks
