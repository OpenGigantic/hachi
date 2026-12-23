"""BB-435: what a person types or pastes into the chat arrives, whole.

The composer was a single line: a paste lost everything after its first line. After Escape
it lost the focus without a sign, and the keys typed next went nowhere.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from textual import events
from textual.pilot import Pilot

from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.composer import Composer
from hachi.tui.cockpit.data import CockpitData
from hachi.tui.cockpit.screen import CockpitScreen
from hachi.tui.cockpit.views.chat import ChatView

Body = Callable[[Pilot[None], Composer], Awaitable[None]]


def _run(body: Body) -> None:
    async def _main() -> None:
        async with CockpitApp().run_test(size=(80, 24)) as pilot:
            await body(pilot, pilot.app.screen.query_one(Composer))

    asyncio.run(_main())


def _sent(pilot: Pilot[None]) -> list[str]:
    chat = pilot.app.screen.query_one(ChatView)
    return [message.text for message in chat._messages if message.speaker == "you"]


async def _paste(pilot: Pilot[None], text: str) -> None:
    pilot.app.post_message(events.Paste(text))
    await pilot.pause()


def test_a_paste_keeps_all_its_lines() -> None:
    async def _body(pilot: Pilot[None], composer: Composer) -> None:
        await _paste(pilot, "line one\nline two\n\nline four")
        assert composer.size.height == 4
        await pilot.press("enter")
        assert _sent(pilot) == ["line one\nline two\n\nline four"]
        await pilot.pause()
        assert composer.size.height == 1

    _run(_body)


@pytest.mark.parametrize("key", ["ctrl+j", "shift+enter", "alt+enter", "shift+\r"])
def test_a_line_can_be_added_by_key(key: str) -> None:
    async def _body(pilot: Pilot[None], _composer: Composer) -> None:
        await pilot.press("a", key, "b", "enter")
        assert _sent(pilot) == ["a\nb"]

    _run(_body)


def test_a_long_draft_leaves_room_for_the_transcript() -> None:
    async def _body(pilot: Pilot[None], composer: Composer) -> None:
        await _paste(pilot, "\n".join("many lines" for _ in range(50)))
        assert composer.size.height == 8

    _run(_body)


def test_escape_keeps_a_draft_and_the_focus() -> None:
    async def _body(pilot: Pilot[None], composer: Composer) -> None:
        await pilot.press("h", "i", "escape", "!")
        assert composer.has_focus
        assert composer.value == "hi!"

    _run(_body)


@pytest.mark.parametrize(
    ("keys", "text"),
    [
        (["h", "e", "l", "l", "o"], "hello"),
        (["slash", "h", "e", "l", "p"], "/help"),
        (["g", "o", "space", "o", "n"], "go on"),
        (["g", "enter"], "g"),
    ],
)
def test_nothing_typed_after_escape_is_lost(keys: list[str], text: str) -> None:
    async def _body(pilot: Pilot[None], composer: Composer) -> None:
        await pilot.press("escape")
        assert "shortcuts" in str(composer.placeholder)
        await pilot.press(*keys)
        assert composer.has_focus
        assert composer.value == text
        assert "send" in str(composer.placeholder)

    _run(_body)


def test_a_g_that_nothing_follows_is_typed() -> None:
    async def _body(pilot: Pilot[None], composer: Composer) -> None:
        await pilot.press("escape", "g")
        screen = pilot.app.screen
        assert isinstance(screen, CockpitScreen)
        screen._clear_g_prefix()  # What the timer does.
        await pilot.pause()
        assert composer.value == "g"

    _run(_body)


def test_a_paste_after_escape_is_not_lost() -> None:
    async def _body(pilot: Pilot[None], composer: Composer) -> None:
        await pilot.press("escape")
        await _paste(pilot, "one\ntwo")
        assert composer.value == "one\ntwo"

    _run(_body)


def test_an_a_is_a_letter_when_no_approval_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(CockpitData, "approvals", lambda _self: [])

    async def _body(pilot: Pilot[None], composer: Composer) -> None:
        await pilot.press("escape", "a", "n", "d")
        assert composer.value == "and"

    _run(_body)
