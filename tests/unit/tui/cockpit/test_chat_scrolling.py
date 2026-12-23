"""BB-434: a chat longer than the screen can be read to its end, and back to its start.

The transcript was as high as the screen and cut off the rest, so nothing could scroll.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from textual.containers import VerticalScroll
from textual.events import MouseScrollUp
from textual.pilot import Pilot

from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.views.chat import ChatView

Body = Callable[[Pilot[None], ChatView, VerticalScroll], Awaitable[None]]


def _run_with_a_long_answer(body: Body) -> None:
    """Run *body* in a chat whose last answer has 60 lines."""

    async def _run() -> None:
        async with CockpitApp().run_test(size=(80, 24)) as pilot:
            chat = pilot.app.screen.query_one(ChatView)
            await _write(pilot, chat, 60)
            await body(pilot, chat, chat.query_one("#chat-scroll", VerticalScroll))

    asyncio.run(_run())


async def _write(pilot: Pilot[None], chat: ChatView, lines: int) -> None:
    """Let Hachi write some more lines."""
    chat._transcript.add("hachi", "\n".join(f"line {number}" for number in range(lines)))
    chat._render_transcript()
    await pilot.pause()


def test_the_transcript_follows_new_text() -> None:
    async def _body(pilot: Pilot[None], chat: ChatView, pane: VerticalScroll) -> None:
        assert pane.max_scroll_y > 0
        assert pane.scroll_y == pane.max_scroll_y
        await _write(pilot, chat, 10)
        assert pane.scroll_y == pane.max_scroll_y

    _run_with_a_long_answer(_body)


@pytest.mark.parametrize("with_shortcuts", [False, True], ids=["composer", "shortcuts"])
def test_keys_scroll_the_transcript(with_shortcuts: bool) -> None:  # noqa: FBT001 (a parameter)
    async def _body(pilot: Pilot[None], _chat: ChatView, pane: VerticalScroll) -> None:
        if with_shortcuts:
            await pilot.press("escape")
        end = pane.scroll_y
        await pilot.press("pageup")
        page_up = pane.scroll_y
        await pilot.press("home")
        start = pane.scroll_y
        await pilot.press("pagedown")
        page_down = pane.scroll_y
        await pilot.press("end")
        await pilot.pause()

        assert 0 == start < page_down < end
        assert 0 < page_up < end
        assert pane.scroll_y == end

    _run_with_a_long_answer(_body)


def test_reading_earlier_text_is_not_interrupted_by_new_text() -> None:
    async def _body(pilot: Pilot[None], chat: ChatView, pane: VerticalScroll) -> None:
        await pilot.press("pageup")
        place = pane.scroll_y
        await _write(pilot, chat, 10)
        assert pane.scroll_y == place

        await pilot.press("pagedown", "pagedown", "pagedown")
        await _write(pilot, chat, 10)
        assert pane.scroll_y == pane.max_scroll_y

    _run_with_a_long_answer(_body)


def test_the_mouse_wheel_scrolls_the_transcript() -> None:
    async def _body(pilot: Pilot[None], _chat: ChatView, pane: VerticalScroll) -> None:
        end = pane.scroll_y
        await pilot._post_mouse_events([MouseScrollUp], "#chat-scroll")
        await pilot.pause()
        assert pane.scroll_y < end

    _run_with_a_long_answer(_body)


def test_a_new_message_shows_the_end_again() -> None:
    async def _body(pilot: Pilot[None], _chat: ChatView, pane: VerticalScroll) -> None:
        await pilot.press("home", "h", "i", "enter")
        await pilot.pause()
        assert pane.scroll_y == pane.max_scroll_y

    _run_with_a_long_answer(_body)


def test_a_short_chat_starts_at_the_top() -> None:
    async def _run() -> None:
        async with CockpitApp().run_test(size=(80, 24)) as pilot:
            chat = pilot.app.screen.query_one(ChatView)
            await _write(pilot, chat, 1)
            pane = chat.query_one("#chat-scroll", VerticalScroll)
            assert chat.query_one("#chat-transcript").region.y == pane.region.y

    asyncio.run(_run())
