"""BB-438: the help stays open, the key hints are visible, and every hint works."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable

import pytest
from textual.pilot import Pilot
from textual.widgets import Input, Static

from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.footer import CockpitFooter
from hachi.tui.cockpit.help import HelpModal
from hachi.tui.cockpit.nav import VIEWS, common_keys, footer_keys
from hachi.tui.cockpit.screen import CockpitScreen
from hachi.tui.cockpit.views.agents import AgentsView
from hachi.tui.cockpit.views.memory import MemoryView
from hachi.tui.cockpit.views.row_filter import SearchWindow
from hachi.tui.cockpit.views.skills import SkillsView
from hachi.tui.cockpit.views.table import CockpitTable

Body = Callable[[Pilot[None], CockpitScreen], Awaitable[None]]


def _run(body: Body, *, size: tuple[int, int] = (80, 24)) -> None:
    """Run *body* in the offline cockpit with its shortcuts on."""

    async def _main() -> None:
        async with CockpitApp().run_test(size=size) as pilot:
            await pilot.press("escape")
            screen = pilot.app.screen
            assert isinstance(screen, CockpitScreen)
            await body(pilot, screen)

    asyncio.run(_main())


def _plain(widget: Static) -> str:
    return str(widget.render())


@pytest.mark.parametrize("view", ["chat", "tasks"])
def test_the_question_mark_opens_the_help_and_it_stays_open(view: str) -> None:
    async def _body(pilot: Pilot[None], screen: CockpitScreen) -> None:
        if view != "chat":
            screen.go(view)
        await pilot.press("question_mark")
        await pilot.pause()
        assert isinstance(pilot.app.screen, HelpModal)
        await pilot.press("question_mark")
        assert pilot.app.screen is screen

    _run(_body)


def test_the_help_fits_a_small_terminal() -> None:
    async def _body(pilot: Pilot[None], _screen: CockpitScreen) -> None:
        await pilot.press("question_mark")
        await pilot.pause()
        window = pilot.app.screen.query_one("HelpModal > Vertical")
        assert window.max_scroll_y == 0
        shown = " ".join(_plain(static) for static in pilot.app.screen.query(Static))
        assert "⌃Q" in shown
        assert "quit" in shown

    _run(_body)


@pytest.mark.parametrize("view", [view.view_id for view in VIEWS])
def test_the_footer_shows_its_keys_in_80_columns(view: str) -> None:
    async def _body(_pilot: Pilot[None], screen: CockpitScreen) -> None:
        screen.go(view)
        footer = screen.query_one(CockpitFooter)
        assert footer.content_size.height == 1
        shown = _plain(footer)
        assert len(shown) <= footer.content_size.width
        assert shown.endswith("⌃Q quit")

    _run(_body)


_SINGLE_KEYS = {"↵": "enter", "↑↓": "down", "/": "slash", "?": "question_mark", "1-6": "3"}


@pytest.mark.parametrize("view", [view.view_id for view in VIEWS if view.view_id != "chat"])
def test_every_key_in_the_footer_of_a_view_has_a_handler(view: str) -> None:
    async def _body(_pilot: Pilot[None], screen: CockpitScreen) -> None:
        for hint in [*footer_keys(view), *common_keys(view)]:
            if "⌃" in hint.key:
                continue  # The app and the screen bind these, for every view.
            called: list[str] = []
            screen._dispatch_optional = lambda widget, method, *_args, seen=called: seen.append(  # type: ignore[method-assign]
                method if hasattr(widget, method) else "missing"
            )
            screen.go = called.append  # type: ignore[method-assign]
            screen.open_help = lambda seen=called: seen.append("help")  # type: ignore[method-assign]
            screen._current_view = view
            key = _SINGLE_KEYS.get(hint.key, hint.key)
            assert screen._handle_key(_key(key)), hint
            assert called, hint
            assert "missing" not in called, hint

    _run(_body)


def _key(name: str) -> object:
    from textual.events import Key

    return Key(name, name if len(name) == 1 else None)


def test_a_filter_shows_the_rows_that_contain_a_text() -> None:
    async def _body(pilot: Pilot[None], screen: CockpitScreen) -> None:
        screen.go("agents")
        table = screen.query_one(AgentsView).query_one(CockpitTable)
        everything = len(table._rows)
        role = table._rows[0].cells[1].text

        await pilot.press("slash", *role, "enter")

        assert pilot.app.screen is screen
        assert 0 < len(table._rows) <= everything
        assert all(role in " ".join(cell.text for cell in row.cells) for row in table._rows)
        assert f"of {everything} shown" in table._countdown

        await pilot.press("slash", "x", "x", "x", "enter")
        assert table._rows == []
        await pilot.press("slash")
        pilot.app.screen.query_one(Input).value = ""
        await pilot.press("enter")
        assert len(table._rows) == everything

    _run(_body)


def test_a_cancelled_filter_changes_nothing() -> None:
    async def _body(pilot: Pilot[None], screen: CockpitScreen) -> None:
        screen.go("skills")
        skills = screen.query_one(SkillsView)
        before = list(skills._skills)
        await pilot.press("slash", "z", "z", "escape")
        assert pilot.app.screen is screen
        assert skills._skills == before

    _run(_body)


def test_the_memory_search_asks_the_memory() -> None:
    async def _body(pilot: Pilot[None], screen: CockpitScreen) -> None:
        screen.go("memory")
        await pilot.press("slash")
        window = pilot.app.screen
        assert isinstance(window, SearchWindow)
        window.query_one(Input).value = "tea"
        await pilot.press("enter")
        assert '"tea"' in _plain(screen.query_one(MemoryView).query_one("#mem-recall", Static))

    _run(_body)


def test_the_table_header_is_visible() -> None:
    async def _body(_pilot: Pilot[None], screen: CockpitScreen) -> None:
        screen.go("tasks")
        await _pilot.pause()
        header = screen.query_one("#tasks-table #ct-header", Static)
        assert header.content_size.height == 1
        assert re.search(r"state\s+kind\s+label", _plain(header))

    _run(_body)
