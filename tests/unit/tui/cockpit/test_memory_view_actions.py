"""Tests for the memory view's delete and add actions against a live gateway."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from textual.pilot import Pilot

from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.screen import CockpitScreen
from hachi.tui.cockpit.views.memory import MemoryView

_MEMORY = {
    "groups": [
        {
            "id": "core_memory",
            "title": "core",
            "facts": [{"id": "fact-1", "text": "likes tea"}, {"id": "fact-2", "text": "uses vim"}],
        }
    ],
    "blocked": [],
}
_CORE_LAYER = 2
_USER_LAYER = 3


class _Gateway:
    """Answers the memory routes and records the writes the cockpit sends."""

    def __init__(self, add_status: int = 200, add_body: object = None, delete_status: int = 200):
        self.writes: list[tuple[str, str, object]] = []
        self._add = (add_status, add_body)
        self._delete_status = delete_status

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/memory":
            return httpx.Response(200, json=_MEMORY, request=request)
        if request.method == "GET" and path == "/memory/recall":
            return httpx.Response(200, json=[], request=request)
        if request.method in ("POST", "DELETE"):
            body = json.loads(request.content) if request.content else None
            self.writes.append((request.method, path, body))
            if request.method == "POST":
                status, payload = self._add
                return httpx.Response(status, json=payload, request=request)
            return httpx.Response(self._delete_status, json={"ok": True}, request=request)
        return httpx.Response(404, json={"detail": "not served"}, request=request)


def _run(
    monkeypatch: pytest.MonkeyPatch,
    gateway: _Gateway,
    layer: int,
    action: Callable[[Pilot[None], MemoryView], Awaitable[None]],
) -> list[str]:
    """Open the memory view on *layer*, run *action*, and return the toasts it showed."""
    real_client = httpx.Client
    transport = httpx.MockTransport(gateway.handle)

    def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _fake_client)
    toasts: list[str] = []
    monkeypatch.setattr(
        CockpitScreen, "notify_toast", lambda _self, text, **_kwargs: toasts.append(text)
    )

    async def _body() -> None:
        async with CockpitApp(base_url="http://gateway.test").run_test(headless=True) as pilot:
            screen = pilot.app.screen
            assert isinstance(screen, CockpitScreen)
            screen.go("memory")
            await pilot.pause()
            view = screen.query_one(MemoryView)
            view.select_layer(layer)
            toasts.clear()
            await action(pilot, view)
            await pilot.pause()

    asyncio.run(_body())
    return toasts


async def _delete(_pilot: Pilot[None], view: MemoryView) -> None:
    view.delete_selected()


def _add(text: str | None) -> Callable[[Pilot[None], MemoryView], Awaitable[None]]:
    async def _action(pilot: Pilot[None], view: MemoryView) -> None:
        view.add_fact()
        await pilot.pause()
        pilot.app.screen.dismiss(text)

    return _action


@pytest.mark.parametrize("action", [_delete, _add("x")], ids=["delete", "add"])
def test_an_action_outside_a_vault_layer_asks_for_one(
    monkeypatch: pytest.MonkeyPatch, action: Callable[[Pilot[None], MemoryView], Awaitable[None]]
) -> None:
    gateway = _Gateway()
    toasts = _run(monkeypatch, gateway, 0, action)
    assert toasts == ["select a vault layer (core/user/agent) first"]
    assert gateway.writes == []


def test_the_view_opens_on_the_active_layer(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = _Gateway()
    real_client = httpx.Client
    transport = httpx.MockTransport(gateway.handle)

    def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _fake_client)
    toasts: list[str] = []
    monkeypatch.setattr(
        CockpitScreen, "notify_toast", lambda _self, text, **_kwargs: toasts.append(text)
    )

    async def _body() -> None:
        async with CockpitApp(base_url="http://gateway.test").run_test(headless=True) as pilot:
            screen = pilot.app.screen
            assert isinstance(screen, CockpitScreen)
            screen.go("memory")
            await pilot.pause()
            await pilot.press("x")
            await pilot.pause()

    asyncio.run(_body())
    assert toasts == ["select a vault layer (core/user/agent) first"]
    assert gateway.writes == []


def _open_memory_view(
    monkeypatch: pytest.MonkeyPatch,
    gateway: _Gateway,
    action: Callable[[Pilot[None], CockpitScreen], Awaitable[None]],
) -> list[str]:
    """Open the memory view through the real keymap, run *action*, and return the toasts."""
    real_client = httpx.Client
    transport = httpx.MockTransport(gateway.handle)

    def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _fake_client)
    toasts: list[str] = []
    monkeypatch.setattr(
        CockpitScreen, "notify_toast", lambda _self, text, **_kwargs: toasts.append(text)
    )

    async def _body() -> None:
        async with CockpitApp(base_url="http://gateway.test").run_test(headless=True) as pilot:
            screen = pilot.app.screen
            assert isinstance(screen, CockpitScreen)
            screen.go("memory")
            await pilot.pause()
            await action(pilot, screen)
            await pilot.pause()

    asyncio.run(_body())
    return toasts


def test_a_number_key_selects_that_layer_so_its_facts_can_be_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-185: keys 1 to 6 select a rail layer, which makes x and a usable."""
    gateway = _Gateway()

    async def _action(pilot: Pilot[None], screen: CockpitScreen) -> None:
        await pilot.press("3")
        await pilot.pause()
        view = screen.query_one(MemoryView)
        assert view.query_one("#mem-rail-2").has_class("mem-rail-item-selected")
        assert "Vault  core  2 facts" in str(view.query_one("#mem-vault-facts").content)
        await pilot.press("x")

    toasts = _open_memory_view(monkeypatch, gateway, _action)
    assert gateway.writes == [("DELETE", "/memory/facts/fact-1", None)]
    assert toasts == ["fact deleted"]


def test_clicking_a_rail_layer_selects_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-185: a click on a rail layer selects it too."""
    gateway = _Gateway(add_body={"id": "abcdef1234567890"})

    async def _action(pilot: Pilot[None], screen: CockpitScreen) -> None:
        await pilot.click("#mem-rail-4")
        await pilot.pause()
        assert screen.query_one("#mem-rail-4").has_class("mem-rail-item-selected")
        await pilot.press("a")
        await pilot.pause()
        pilot.app.screen.dismiss("prefers short answers")

    toasts = _open_memory_view(monkeypatch, gateway, _action)
    assert gateway.writes == [
        ("POST", "/memory/facts", {"group": "agent_profile", "text": "prefers short answers"})
    ]
    assert toasts == ["fact added [abcdef123456]"]


def test_the_rail_numbers_each_layer(monkeypatch: pytest.MonkeyPatch) -> None:
    labels: list[str] = []

    async def _action(_pilot: Pilot[None], screen: CockpitScreen) -> None:
        view = screen.query_one(MemoryView)
        labels.extend(str(view.query_one(f"#mem-rail-{i}").content).strip() for i in range(6))

    _open_memory_view(monkeypatch, _Gateway(), _action)
    assert labels == [
        "1  Active (ctx)",
        "2  Sessions",
        "3  Vault  core",
        "4  Vault  user",
        "5  Vault  agent",
        "6  Quarantine",
    ]


def test_deleting_the_selected_fact_sends_its_id(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = _Gateway()
    toasts = _run(monkeypatch, gateway, _CORE_LAYER, _delete)
    assert gateway.writes == [("DELETE", "/memory/facts/fact-1", None)]
    assert toasts == ["fact deleted"]


def test_a_failed_delete_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    toasts = _run(monkeypatch, _Gateway(delete_status=500), _CORE_LAYER, _delete)
    assert toasts == ["delete failed (offline or vault unavailable)"]


def test_deleting_from_an_empty_layer_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = _Gateway()
    toasts = _run(monkeypatch, gateway, _USER_LAYER, _delete)
    assert toasts == ["no facts to delete"]
    assert gateway.writes == []


@pytest.mark.parametrize(
    ("status", "body", "toast"),
    [
        (200, {"id": "abcdef1234567890"}, "fact added [abcdef123456]"),
        (200, {"id": "BLOCKED: looks like a secret"}, "fact blocked by MemoryGuard"),
        (200, {"id": "LIMIT_REACHED"}, "vault limit reached; curate first"),
        (200, {}, "add failed (offline or vault unavailable)"),
        (500, {"detail": "down"}, "add failed (offline or vault unavailable)"),
    ],
    ids=["added", "blocked", "limit", "no-id", "error"],
)
def test_adding_a_fact_reports_the_gateway_result(
    monkeypatch: pytest.MonkeyPatch, status: int, body: object, toast: str
) -> None:
    gateway = _Gateway(add_status=status, add_body=body)
    toasts = _run(monkeypatch, gateway, _CORE_LAYER, _add("prefers short answers"))
    assert gateway.writes == [
        ("POST", "/memory/facts", {"group": "core_memory", "text": "prefers short answers"})
    ]
    assert toasts == [toast]


def test_cancelling_the_add_modal_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = _Gateway()
    toasts = _run(monkeypatch, gateway, _CORE_LAYER, _add(None))
    assert gateway.writes == []
    assert toasts == []
