"""BB-433: the terminal UI shows each answer below its own question.

The chat applied whatever followed its cursor to the message on the screen, so from the
second message on it showed the answer of the turn before.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from textual.pilot import Pilot
from textual.widgets import Static

from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.approval import ApprovalModal
from hachi.tui.cockpit.views.chat import ChatView
from tests.integration.gateway_restarts import TOKEN, Gateway, World, run_gateway, set_tier


@asynccontextmanager
async def _chat(gateway: Gateway) -> AsyncIterator[tuple[Pilot[None], ChatView]]:
    """Open the terminal UI on *gateway*, with its chat in front."""
    app = CockpitApp(base_url=str(gateway.http.base_url), token=TOKEN)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        chat = app.screen.query_one(ChatView)
        try:
            yield pilot, chat
        finally:  # A turn that a failed test left behind would keep the app open.
            for session_id in list(gateway.runtime._agents):
                await asyncio.to_thread(gateway.runtime.interrupt_session, session_id)


async def _until(is_true: Callable[[], bool]) -> None:
    async with asyncio.timeout(20):
        while not is_true():
            await asyncio.sleep(0.01)


def _lines(chat: ChatView) -> list[tuple[str, str]]:
    return [(message.speaker, message.text) for message in chat._messages]


def _answers(chat: ChatView) -> int:
    return sum(m.speaker == "hachi" and "RESULT" in m.text for m in chat._messages)


async def _ask(chat: ChatView, text: str) -> None:
    """Send *text*, and wait until the chat shows one more answer."""
    before = _answers(chat)
    chat._on_composer_submit(text)
    await _until(lambda: _answers(chat) > before)
    await _until(lambda: not any(message.is_streaming for message in chat._messages))


def test_each_answer_follows_its_own_question(world: World) -> None:
    async def _body(gateway: Gateway) -> list[tuple[str, str]]:
        async with _chat(gateway) as (_pilot, chat):
            for text in ("one", "two", "three"):
                await _ask(chat, text)
            return _lines(chat)

    with run_gateway() as gateway:
        lines = asyncio.run(_body(gateway))

    assert lines == [
        ("you", "one"),
        ("hachi", "RESULT one"),
        ("you", "two"),
        ("hachi", "RESULT two"),
        ("you", "three"),
        ("hachi", "RESULT three"),
    ]


def test_an_approval_in_a_later_turn_is_shown(world: World, tmp_path: Path) -> None:
    """The chat had stopped reading at the end of the turn before."""
    allowed, note = tmp_path / "allowed", tmp_path / "outside.txt"
    allowed.mkdir()
    note.write_text("from outside", encoding="utf-8")
    set_tier("guided", allowed)
    call = json.dumps({"name": "read_file", "input": {"path": str(note)}})

    async def _body(gateway: Gateway) -> list[tuple[str, str]]:
        async with _chat(gateway) as (pilot, chat):
            await _ask(chat, "one")
            chat._on_composer_submit(f"CALL {call}")
            await _until(lambda: isinstance(pilot.app.screen, ApprovalModal))
            await pilot.press("y")
            await _until(lambda: _answers(chat) == 2)
            await pilot.app.workers.wait_for_complete()
            return _lines(chat)

    with run_gateway() as gateway:
        lines = asyncio.run(_body(gateway))

    assert lines[1] == ("hachi", "RESULT one")
    assert "from outside" in lines[-1][1]
    assert [text.split()[:2] for speaker, text in lines if speaker == "tool"] == [
        ["✓", "read_file"]
    ]


def test_a_turn_of_another_client_stays_out_of_the_answer(world: World) -> None:
    async def _body(gateway: Gateway) -> list[tuple[str, str]]:
        async with _chat(gateway) as (_pilot, chat):
            await _ask(chat, "mine")
            session_id = chat._session_id
            assert session_id is not None
            await asyncio.to_thread(gateway.say, session_id, "theirs")
            await _ask(chat, "mine again")
            return _lines(chat)

    with run_gateway() as gateway:
        lines = asyncio.run(_body(gateway))

    assert [text for _speaker, text in lines] == [
        "mine",
        "RESULT mine",
        "mine again",
        "RESULT mine again",
    ]


def test_a_message_sent_while_hachi_works_gets_its_own_answer(world: World) -> None:
    async def _body(gateway: Gateway) -> list[tuple[str, str]]:
        async with _chat(gateway) as (pilot, chat):
            hold = world.model.hold = threading.Event()
            chat._on_composer_submit("first")
            await _until(lambda: bool(world.model.requests))
            chat._on_composer_submit("second")
            await pilot.pause()
            hold.set()
            await _until(lambda: _answers(chat) == 2)
            await pilot.app.workers.wait_for_complete()
            return _lines(chat)

    with run_gateway() as gateway:
        lines = asyncio.run(_body(gateway))

    assert lines == [
        ("you", "first"),
        ("hachi", "RESULT first"),
        ("you", "second"),
        ("hachi", "RESULT second"),
    ]


def test_the_side_panel_counts_each_turn(world: World) -> None:
    """BB-440: the panel stayed at 0 tokens and $0.00, whatever the conversation used."""

    async def _body(gateway: Gateway) -> list[str]:
        panels: list[str] = []
        async with _chat(gateway) as (_pilot, chat):
            for text in ("one", "two"):
                await _ask(chat, text)
                await _until(lambda: not chat.is_working)
                panels.append(str(chat.query_one("#chat-rail", Static).render()))
        return panels

    with run_gateway() as gateway:
        first, second = asyncio.run(_body(gateway))

    assert "tokens  2,000" in first
    assert "tokens  4,000" in second
