"""Tests for the approval modal the chat view opens from a permission.requested event."""

from __future__ import annotations

import asyncio

import pytest

from hachi.client.sse import RuntimeEvent
from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.approval import ApprovalModal
from hachi.tui.cockpit.data import CockpitData
from hachi.tui.cockpit.help import HelpModal
from hachi.tui.cockpit.screen import CockpitScreen
from hachi.tui.cockpit.views.chat import ChatView

_PERMISSION_EVENT = RuntimeEvent(
    sequence=1,
    event_type="permission.requested",
    payload={
        "request_id": "req-1",
        "operation": "write",
        "tool": "write_file",
        "target": "notes.txt",
        "reason": "save the summary",
        "policy_summary": "asks first",
    },
    time="2026-12-09T10:00:00Z",
)


def test_an_approval_that_arrives_under_another_overlay_can_still_be_decided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-186: the modal acts through the chat view's cockpit screen, not the top screen."""
    decisions: list[tuple[str, str]] = []
    toasts: list[str] = []
    monkeypatch.setattr(
        CockpitData,
        "decide_approval",
        lambda _self, request_id, action, rationale="": (
            decisions.append((request_id, action)) or {}
        ),
    )
    monkeypatch.setattr(
        CockpitScreen, "notify_toast", lambda _self, text, **_kwargs: toasts.append(text)
    )

    async def _body() -> None:
        async with CockpitApp().run_test(headless=True) as pilot:
            cockpit = pilot.app.screen
            assert isinstance(cockpit, CockpitScreen)
            await pilot.app.push_screen(HelpModal())
            await pilot.pause()
            assert isinstance(pilot.app.screen, HelpModal)

            cockpit.query_one(ChatView)._apply_event(_PERMISSION_EVENT)
            await pilot.pause()
            assert isinstance(pilot.app.screen, ApprovalModal)

            await pilot.press("y")
            await pilot.pause()
            assert isinstance(pilot.app.screen, HelpModal)

    asyncio.run(_body())
    assert decisions == [("req-1", "allow")]
    assert len(toasts) == 1
    assert toasts[0].endswith("allowed once")
