"""BB-438: the help stays open, the key hints are visible, and every hint works."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from functools import partial

import pytest
from textual.events import Key
from textual.pilot import Pilot
from textual.widgets import Input, Static

from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.approval import ApprovalModal
from hachi.tui.cockpit.footer import CockpitFooter
from hachi.tui.cockpit.help import HelpModal
from hachi.tui.cockpit.nav import VIEWS, common_keys, footer_keys, palette_items
from hachi.tui.cockpit.palette import CommandPalette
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


_SINGLE_KEYS = {
    "↵": "enter",
    "↑↓": "down",
    "←→": "right",
    "/": "slash",
    "?": "question_mark",
    "1-6": "3",
    "Enter": "enter",
}


_DATA_VIEWS = [view.view_id for view in VIEWS if view.view_id != "chat"]


def _assert_works(screen: CockpitScreen, view: str, key: str) -> None:
    """Fail unless *key* does something in *view*. It isn't carried out."""
    called: list[str] = []

    def _dispatch(widget: object, method: str, *_args: object) -> None:
        called.append(method if hasattr(widget, method) else "missing")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(screen, "_dispatch_optional", _dispatch)
        patch.setattr(screen, "go", called.append)
        patch.setattr(screen, "open_help", partial(called.append, "help"))
        patch.setattr(screen, "_current_view", view)
        assert screen._handle_key(_key(_SINGLE_KEYS.get(key, key))), f"{view}: {key}"
    assert called, f"{view}: {key}"
    assert "missing" not in called, f"{view}: {key}"


@pytest.mark.parametrize("view", _DATA_VIEWS)
def test_every_key_in_the_footer_of_a_view_has_a_handler(view: str) -> None:
    async def _body(_pilot: Pilot[None], screen: CockpitScreen) -> None:
        for hint in [*footer_keys(view), *common_keys(view)]:
            if "⌃" not in hint.key:  # The app and the screen bind those, for every view.
                _assert_works(screen, view, hint.key)

    _run(_body)


@pytest.mark.parametrize("view", _DATA_VIEWS)
def test_every_key_named_inside_a_view_has_a_handler(view: str) -> None:
    """BB-439: the panes offered [H], [G], [e], [x], and others that did nothing."""

    async def _body(pilot: Pilot[None], screen: CockpitScreen) -> None:
        screen.go(view)
        pane = screen.query_one(f"#view-{view}")
        for _ in range(8):  # The longest list of sections has six.
            await pilot.pause()
            shown = "\n".join(_plain(static) for static in pane.query(Static))
            for hint in re.findall(r"\[(\w|Enter)(?: \w+)*\]", shown):
                _assert_works(screen, view, hint)
            move = getattr(pane, "move_selection", None)
            if move is not None:
                move(1)

    _run(_body, size=(200, 60))


def _key(name: str) -> Key:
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


def test_every_command_in_the_palette_runs() -> None:
    """BB-440: most commands only showed a message, about work that nobody did."""

    async def _body(pilot: Pilot[None], screen: CockpitScreen) -> None:
        for item in palette_items():
            if item.action == "do:quit":
                continue
            palette = CommandPalette(screen)
            await pilot.app.push_screen(palette)
            palette._selected = palette._filtered.index(item)
            await pilot.press("enter")
            await pilot.pause()
            assert palette not in pilot.app.screen_stack, item
            if item.action.startswith("go:"):
                assert screen._current_view == item.action.removeprefix("go:")
            while pilot.app.screen is not screen:
                pilot.app.pop_screen()
                await pilot.pause()

    _run(_body)


def test_opening_the_approval_from_the_palette_does_not_answer_it() -> None:
    """The Enter that runs the command must not reach the window that the command opens."""

    async def _body(pilot: Pilot[None], _screen: CockpitScreen) -> None:
        await pilot.press("ctrl+k", *"approval that", "enter")
        await pilot.pause()
        assert isinstance(pilot.app.screen, ApprovalModal)

    _run(_body)


def test_quitting_from_the_palette_closes_hachi() -> None:
    async def _body(pilot: Pilot[None], _screen: CockpitScreen) -> None:
        await pilot.press("ctrl+k", *"quit", "enter")
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()
        assert not pilot.app.is_running

    _run(_body)


def test_the_selected_command_stays_in_view() -> None:
    async def _body(pilot: Pilot[None], _screen: CockpitScreen) -> None:
        await pilot.press("ctrl+k", *["down"] * (len(palette_items()) - 1))
        await pilot.pause()
        pane = pilot.app.screen.query_one("#palette-list")
        lines = pane.query_one(Static).size.height
        assert pane.scroll_y + pane.size.height >= lines - 1

    _run(_body)


def test_the_arrow_keys_change_the_tab_of_the_tasks() -> None:
    """BB-439: six tabs were shown, and no key reached the other five."""

    async def _body(pilot: Pilot[None], screen: CockpitScreen) -> None:
        screen.go("tasks")
        table = screen.query_one("#tasks-table", CockpitTable)
        await pilot.press("right")
        assert [tab.label for tab in table._tabs if tab.active] == ["scheduled"]
        assert [row.cells[2].text for row in table._rows] == ["Daily digest"]
        await pilot.press("left", "left")
        assert [tab.label for tab in table._tabs if tab.active] == ["blocked"]

    _run(_body)


@pytest.mark.parametrize(("width", "columns"), [(80, 3), (120, 6)])
def test_the_table_uses_the_room_beside_the_details(width: int, columns: int) -> None:
    """The columns were laid out below the details, where nobody could see the last three."""

    async def _body(pilot: Pilot[None], screen: CockpitScreen) -> None:
        screen.go("tasks")
        await pilot.pause()
        header = screen.query_one("#tasks-table #ct-header", Static)
        visible = _plain(header)[: header.content_size.width].split()
        assert visible == ["state", "kind", "label", "owner", "age", "retry"][:columns]

    _run(_body, size=(width, 40))


@pytest.mark.parametrize("view", ["audit", "connections", "agents", "approvals", "tasks"])
def test_a_table_shows_whole_columns_at_80_columns(view: str) -> None:
    """A column without room left one letter and an ellipsis at the end of each row."""

    async def _body(pilot: Pilot[None], screen: CockpitScreen) -> None:
        screen.go(view)
        await pilot.pause()
        await pilot.pause()  # The table fits its columns after the first layout.
        table = screen.query_one(f"#{view}-table")
        lines = [
            *table.query("#ct-header").results(Static),
            *table.query(".ct-row").results(Static),
        ]
        assert len(lines) > 1
        assert [_plain(line) for line in lines if len(_plain(line)) > line.content_size.width] == []

    _run(_body, size=(80, 24))


def test_the_details_name_the_decision_in_full() -> None:
    async def _body(pilot: Pilot[None], screen: CockpitScreen) -> None:
        screen.go("audit")
        await pilot.pause()
        details = _plain(screen.query_one("#audit-table #ct-insp-content", Static))
        assert "decision automatic" in details

    _run(_body, size=(120, 40))
