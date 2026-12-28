"""BB-436: stopping and quitting end the turn, say so, and take about a second.

Quitting waited until the turn was finished, or until nobody had answered its approval,
because the app joins the thread that waits for the gateway's answer.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import pytest
from textual.pilot import Pilot

from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.approval import ApprovalModal
from hachi.tui.cockpit.composer import Composer
from hachi.tui.cockpit.views.chat import ChatView
from tests.integration.gateway_restarts import (
    TOKEN,
    Gateway,
    World,
    run_gateway,
    set_tier,
    sql,
)

_STOPPED = "The task was stopped before it was finished. Send the message again to restart."
_OUTSIDE = 'CALL {"name": "read_file", "input": {"path": "/etc/hosts"}}'

Body = Callable[[Pilot[None], ChatView], Awaitable[None]]


async def _until(is_true: Callable[[], bool]) -> None:
    async with asyncio.timeout(20):
        while not is_true():
            await asyncio.sleep(0.01)


def _run(gateway: Gateway, body: Body) -> float:
    """Run *body* in the terminal UI, and return how long the app took to end after it."""
    ended = 0.0

    def _rescue() -> None:
        """End a turn that keeps the app open, so a broken app fails and doesn't hang."""
        for session_id in list(gateway.runtime._agents):
            gateway.runtime.interrupt_session(session_id)

    rescue = threading.Timer(8, _rescue)

    async def _main() -> None:
        nonlocal ended
        app = CockpitApp(base_url=str(gateway.http.base_url), token=TOKEN)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            try:
                await body(pilot, app.screen.query_one(ChatView))
            finally:
                ended = time.monotonic()
                rescue.start()

    asyncio.run(_main())
    rescue.cancel()
    return time.monotonic() - ended


async def _send(pilot: Pilot[None], text: str) -> None:
    pilot.app.screen.query_one(Composer).value = text
    await pilot.press("enter")


def _saved_replies() -> list[str]:
    rows = sql("SELECT content FROM messages WHERE role = 'assistant' ORDER BY id")
    return [str(row[0]) for row in rows]


@pytest.fixture
def held(world: World) -> World:
    """A model that starts to think and doesn't answer."""
    world.model.hold = threading.Event()
    return world


@pytest.fixture(autouse=True)
def _release(world: World) -> Iterator[None]:
    yield
    if world.model.hold is not None:
        world.model.hold.set()


@pytest.mark.parametrize("key", ["escape", "ctrl+c"])
def test_a_stopped_turn_says_so_and_the_composer_stays_ready(held: World, key: str) -> None:
    async def _body(pilot: Pilot[None], chat: ChatView) -> None:
        await _send(pilot, "think")
        await _until(lambda: bool(held.model.requests))
        await pilot.press("a", "n", "d", key)
        await _until(lambda: not chat.is_working)
        await pilot.app.workers.wait_for_complete()

        assert [m.text for m in chat._messages] == ["think", _STOPPED]
        composer = chat.query_one(Composer)
        assert composer.has_focus
        assert composer.value == "and"

    with run_gateway() as gateway:
        _run(gateway, _body)


def test_a_waiting_message_is_not_sent_after_a_stop(held: World) -> None:
    async def _body(pilot: Pilot[None], chat: ChatView) -> None:
        await _send(pilot, "first")
        await _until(lambda: bool(held.model.requests))
        await _send(pilot, "second")
        await pilot.press("escape")
        await _until(lambda: not chat.is_working)

    with run_gateway() as gateway:
        _run(gateway, _body)

    assert len(held.model.requests) == 1


def test_quitting_while_the_model_thinks_stops_the_turn_first(held: World) -> None:
    async def _body(pilot: Pilot[None], _chat: ChatView) -> None:
        await _send(pilot, "think")
        await _until(lambda: bool(held.model.requests))
        started = time.monotonic()
        await pilot.press("ctrl+q")
        await _until(lambda: pilot.app._exit)
        assert time.monotonic() - started < 3

    with run_gateway() as gateway:
        seconds = _run(gateway, _body)

    assert seconds < 3
    assert _saved_replies() == ["[CANCELLED]"]


def test_quitting_denies_an_approval_that_waits(world: World, tmp_path: Path) -> None:
    set_tier("guided", tmp_path)

    async def _body(pilot: Pilot[None], _chat: ChatView) -> None:
        await _send(pilot, _OUTSIDE)
        await _until(lambda: isinstance(pilot.app.screen, ApprovalModal))
        await pilot.press("ctrl+q")
        await _until(lambda: pilot.app._exit)

    with run_gateway() as gateway:
        seconds = _run(gateway, _body)

    assert seconds < 3
    assert len(world.model.requests) == 1


def test_an_approval_decided_elsewhere_closes_its_window(world: World, tmp_path: Path) -> None:
    set_tier("guided", tmp_path)

    async def _body(pilot: Pilot[None], chat: ChatView) -> None:
        await _send(pilot, _OUTSIDE)
        await _until(lambda: isinstance(pilot.app.screen, ApprovalModal))
        window = pilot.app.screen
        assert isinstance(window, ApprovalModal)
        path, decision = f"/approvals/{window.request_id}", {"action": "deny"}
        await asyncio.to_thread(gateway.http.post, path, json=decision)
        await _until(lambda: not isinstance(pilot.app.screen, ApprovalModal))
        await _until(lambda: not chat.is_working)

    with run_gateway() as gateway:
        _run(gateway, _body)


def test_ctrl_c_clears_the_draft_and_quits_on_the_second_press(world: World) -> None:
    async def _body(pilot: Pilot[None], chat: ChatView) -> None:
        await pilot.press("h", "i", "ctrl+c")
        assert chat.query_one(Composer).value == ""
        await pilot.press("ctrl+c")
        assert not pilot.app._exit
        shown = [notification.message for notification in pilot.app._notifications]
        assert shown == [
            "Cleared the message. Press Ctrl+Q to quit.",
            "Press Ctrl+C again to quit, or Ctrl+Q at any time.",
        ]
        await pilot.press("ctrl+c")
        await _until(lambda: pilot.app._exit)

    with run_gateway() as gateway:
        _run(gateway, _body)


def test_a_stop_while_the_session_starts_keeps_the_message_back(world: World) -> None:
    async def _body(pilot: Pilot[None], chat: ChatView) -> None:
        boot = gateway.runtime.hold_boot = threading.Event()
        await _send(pilot, "too early")
        await _until(gateway.runtime.boot_started.is_set)
        await pilot.press("escape")
        boot.set()
        await pilot.app.workers.wait_for_complete()
        said = [message.text for message in chat._messages]
        assert said == ["too early", "The message was not sent, because you stopped it."]

    with run_gateway() as gateway:
        _run(gateway, _body)

    assert world.model.requests == []
