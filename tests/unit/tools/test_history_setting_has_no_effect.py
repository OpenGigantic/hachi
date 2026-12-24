"""``memory.enable_session_history`` does nothing, so nothing may offer it as a switch.

Hachi always saves conversations: resuming, searching, and the web UI read them.
"""

from __future__ import annotations

import asyncio

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Static

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.tools.config_tools import register_config_tools
from hachi.tui.cockpit.data import CockpitData
from hachi.tui.cockpit.views.settings import SettingsView

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")

SETTING = "memory.enable_session_history"


@pytest.fixture
def tools() -> ToolRegistry:
    registry = ToolRegistry()
    register_config_tools(registry)
    return registry


def test_the_agent_is_not_offered_the_setting(tools: ToolRegistry) -> None:
    """BB-609: the agent offered to stop saving conversations, and they were still saved."""
    offered = next(tool for tool in tools.get_schemas() if tool["name"] == "set_agent_config")

    assert "enable_session_history" not in str(offered)


def test_the_agent_learns_that_the_setting_has_no_effect(tools: ToolRegistry) -> None:
    change = {"key": SETTING, "value": "false"}

    answer = str(tools.execute(ToolCall(id="1", name="set_agent_config", input=change)))

    assert "no effect" in answer
    assert "always saves conversations" in answer


def test_the_terminal_ui_does_not_show_it_as_a_switch() -> None:
    """BB-609: the settings panel said "session history off" while Hachi saved every chat."""

    class _Settings(App[None]):
        def compose(self) -> ComposeResult:
            yield SettingsView()

    async def _read_panel() -> str:
        async with _Settings().run_test() as pilot:
            view = pilot.app.query_one(SettingsView)
            view.populate(CockpitData(None))
            view.move_selection(1)
            await pilot.pause()
            return " ".join(str(widget.render()) for widget in pilot.app.query(Static))

    panel = asyncio.run(_read_panel())

    assert "semantic memory" in panel
    assert "session history" not in panel
