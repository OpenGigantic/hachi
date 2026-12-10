"""Tests that a failing view or trust bar can't take down the cockpit screen."""

from __future__ import annotations

import asyncio
import logging

import pytest

from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.screen import CockpitScreen
from hachi.tui.cockpit.trust_bar import TrustBar
from hachi.tui.cockpit.views.agents import AgentsView


def _fail(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("boom")


def _screen_errors(caplog: pytest.LogCaptureFixture) -> list[tuple[str, bool]]:
    return [
        (r.getMessage(), r.exc_info is not None)
        for r in caplog.records
        if r.name == "hachi.tui.cockpit.screen" and r.levelno == logging.ERROR
    ]


def test_a_view_that_fails_to_populate_shows_a_toast_and_logs_the_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    toasts: list[str] = []
    monkeypatch.setattr(AgentsView, "populate", _fail)
    monkeypatch.setattr(
        CockpitScreen, "notify_toast", lambda _self, text, **_kwargs: toasts.append(text)
    )

    async def _body() -> None:
        async with CockpitApp().run_test(headless=True) as pilot:
            screen = pilot.app.screen
            assert isinstance(screen, CockpitScreen)
            screen.go("agents")
            await pilot.pause()
            screen.go("tasks")
            await pilot.pause()
            assert screen.query_one("#cockpit-switcher").current == "view-tasks"

    with caplog.at_level(logging.ERROR, logger="hachi.tui.cockpit.screen"):
        asyncio.run(_body())
    assert "populate error: boom" in toasts
    assert _screen_errors(caplog) == [("populating the agents view failed", True)]


def test_a_trust_bar_that_fails_shows_a_toast_and_logs_the_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    toasts: list[str] = []
    monkeypatch.setattr(TrustBar, "set_snapshot", _fail)
    monkeypatch.setattr(
        CockpitScreen, "notify_toast", lambda _self, text, **_kwargs: toasts.append(text)
    )

    async def _body() -> None:
        async with CockpitApp().run_test(headless=True) as pilot:
            await pilot.pause()

    with caplog.at_level(logging.ERROR, logger="hachi.tui.cockpit.screen"):
        asyncio.run(_body())
    assert "trust bar error: boom" in toasts
    assert ("refreshing the trust bar failed", True) in _screen_errors(caplog)
