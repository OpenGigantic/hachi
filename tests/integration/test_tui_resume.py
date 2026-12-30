"""BB-437: a resumed conversation shows its messages, and goes on in the same place."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator

import pytest
from textual.pilot import Pilot
from textual.widgets import Static
from textual.worker import WorkerCancelled

from hachi.core.sessions import SessionStore
from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.composer import Composer
from hachi.tui.cockpit.views.chat import ChatView
from tests.integration.gateway_restarts import (
    TOKEN,
    Gateway,
    World,
    first_run,
    run_gateway,
    sql,
)

Body = Callable[[Pilot[None], ChatView], Awaitable[None]]


def _resume(gateway: Gateway, saved_id: str, body: Body) -> None:
    """Open *saved_id* in the terminal UI, the way ``hachi -c`` does."""
    gateway.runtime._pending_resume_session_id = saved_id

    async def _main() -> None:
        app = CockpitApp(str(gateway.http.base_url), TOKEN, saved_id)
        async with app.run_test(size=(110, 40)) as pilot:
            await pilot.app.workers.wait_for_complete()
            await body(pilot, app.screen.query_one(ChatView))

    asyncio.run(_main())


def _shown(chat: ChatView) -> list[tuple[str, str]]:
    return [(message.speaker, message.text) for message in chat._messages]


async def _say(pilot: Pilot[None], text: str) -> None:
    pilot.app.screen.query_one(Composer).value = text
    await pilot.press("enter")
    while True:
        try:
            await pilot.app.workers.wait_for_complete()
        except WorkerCancelled:
            # A chat that goes on in a new conversation replaces the stream of the old one.
            await pilot.pause()
        else:
            return


def _latest() -> str:
    store = SessionStore()
    try:
        return store.get_latest_session_id() or ""
    finally:
        store.shutdown()


@pytest.fixture(autouse=True)
def _world(world: World) -> Iterator[World]:
    return world


def test_the_earlier_messages_are_on_the_screen() -> None:
    ids = first_run("first question", "second question")

    async def _body(_pilot: Pilot[None], chat: ChatView) -> None:
        assert _shown(chat) == [
            ("you", "first question"),
            ("hachi", "RESULT first question"),
            ("you", "second question"),
            ("hachi", "RESULT second question"),
        ]
        assert not any(message.is_streaming for message in chat._messages)
        pane = str(chat.query_one("#chat-transcript", Static).render())
        assert "first question" in pane
        assert "start with a prompt" not in pane

    with run_gateway() as gateway:
        _resume(gateway, ids.saved, _body)


def test_new_messages_join_the_saved_conversation(world: World) -> None:
    ids = first_run("one")

    async def _go_on(pilot: Pilot[None], chat: ChatView) -> None:
        await _say(pilot, "two")
        await _say(pilot, "three")
        texts = [text for _who, text in _shown(chat)]
        assert texts == ["one", "RESULT one", "two", "RESULT two", "three", "RESULT three"]

    async def _look_again(_pilot: Pilot[None], chat: ChatView) -> None:
        texts = [text for _who, text in _shown(chat)]
        assert texts == ["one", "RESULT one", "two", "RESULT two", "three", "RESULT three"]

    with run_gateway() as gateway:
        _resume(gateway, ids.saved, _go_on)
    assert world.model.user_texts()[:2] == ["one", "two"]
    with run_gateway() as gateway:
        _resume(gateway, _latest(), _look_again)

    assert _latest() == ids.saved


def test_a_conversation_the_gateway_cannot_add_to_goes_on_in_a_new_one(world: World) -> None:
    """One that `hachi run --once` saved has no owner, for example."""
    ids = first_run("one")
    sql("UPDATE sessions SET owner_token_hash = NULL")

    async def _body(pilot: Pilot[None], chat: ChatView) -> None:
        await _say(pilot, "two")
        assert _shown(chat) == [
            ("you", "one"),
            ("hachi", "RESULT one"),
            ("you", "two"),
            ("tool", "The saved conversation can't be added to, so this goes on in a new one."),
            ("hachi", "RESULT two"),
        ]

    with run_gateway() as gateway:
        _resume(gateway, ids.saved, _body)

    assert world.model.user_texts()[:2] == ["one", "two"]


def test_history_that_cannot_be_read_is_explained(world: World) -> None:
    ids = first_run("one")
    sql("UPDATE sessions SET owner_token_hash = 'somebody else'")

    async def _body(pilot: Pilot[None], chat: ChatView) -> None:
        assert "The earlier messages can't be shown" in _shown(chat)[0][1]
        await _say(pilot, "two")
        assert _shown(chat)[-1] == ("hachi", "RESULT two")

    with run_gateway() as gateway:
        _resume(gateway, ids.saved, _body)


def test_continue_picks_the_conversation_with_the_newest_message() -> None:
    older, newer = first_run("older"), first_run("newer")
    assert _latest() == newer.saved

    async def _body(pilot: Pilot[None], _chat: ChatView) -> None:
        await _say(pilot, "again")

    with run_gateway() as gateway:
        _resume(gateway, older.saved, _body)

    assert _latest() == older.saved
