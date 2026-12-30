"""Answering requests in the activity panel beside the chat, and in its sheet on a phone."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from tests.e2e.web_ui.actions import (
    button,
    confirm,
    expect_toast,
    open_page,
    reply_with,
    send,
    start_chat,
    wait_until_stored,
)
from tests.e2e.web_ui.served import Answer

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Locator, Page

    from tests.e2e.web_ui.served import ServedWebUi

PHONE = {"width": 375, "height": 700}


@pytest.fixture(autouse=True)
def _leave_nothing_behind(web_ui: ServedWebUi) -> Iterator[None]:
    yield
    with web_ui.api() as api:
        for request in web_ui.read("/approvals")["pending"]:
            api.post(f"/approvals/{request['request_id']}", json={"action": "deny"})


def panel_of(page: Page) -> Locator:
    return page.get_by_role("complementary", name="Activity")


def ask_to_write(page: Page, web_ui: ServedWebUi, file: Path) -> None:
    call = {"name": "write_file", "input": {"path": str(file), "content": "from the model"}}
    send(page, web_ui, f"Write {file.name}", Answer(call=call), Answer("That is that."))
    expect(page.locator("#hachi-main").get_by_role("group", name="filesystem")).to_be_visible()


def open_panel(page: Page) -> Locator:
    toggle = button(page, "Activity panel")
    if toggle.get_attribute("aria-expanded") == "false":
        toggle.click()
    expect(panel_of(page)).to_be_visible()
    return panel_of(page)


def test_the_panel_stays_as_you_left_it(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    open_panel(page)
    toggle = button(page, "Activity panel")

    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(panel_of(page)).to_have_count(0)
    page.reload()
    expect(toggle).to_have_attribute("aria-expanded", "false")

    toggle.click()
    expect(panel_of(page)).to_be_visible()
    page.reload()
    expect(panel_of(page)).to_be_visible()


@pytest.mark.parametrize("decision", ["Allow once", "Decline"])
def test_a_request_is_answered_in_the_panel(
    page: Page, web_ui: ServedWebUi, tmp_path: Path, decision: str
) -> None:
    file = tmp_path / "from-the-panel.txt"
    start_chat(page, web_ui)
    open_panel(page)
    button(page, "Activity panel").click()
    ask_to_write(page, web_ui, file)

    # While the panel is closed, a button counts what waits.
    button(page, "1 needs you. Open activity").click()
    needs_you = panel_of(page).get_by_role("region", name=re.compile("^Needs you"))
    line = needs_you.locator("button[aria-expanded]")
    line.click()
    expect(needs_you.get_by_text(str(file)).first).to_be_visible()
    needs_you.get_by_role("button", name=re.compile(f"^{decision}")).click()

    expect(needs_you).to_have_count(0)
    wait_until_stored(web_ui, "/approvals", [], lambda stored: stored["pending"])
    expect(button(page, "Send message")).to_be_visible()
    assert file.exists() == (decision == "Allow once")


def test_a_standing_permission_can_be_given_in_the_panel(
    page: Page, web_ui: ServedWebUi, tmp_path: Path
) -> None:
    file = tmp_path / "always-from-the-panel.txt"
    start_chat(page, web_ui)
    needs_you = open_panel(page).get_by_role("region", name=re.compile("^Needs you"))
    ask_to_write(page, web_ui, file)
    needs_you.locator("button[aria-expanded]").click()

    needs_you.get_by_role("button", name=re.compile("^Always allow")).click()
    assert len(web_ui.read("/approvals")["pending"]) == 1
    confirm(needs_you)
    expect(reply_with(page, "That is that.")).to_be_visible()

    file.unlink()
    call = {"name": "write_file", "input": {"path": str(file), "content": "again"}}
    send(page, web_ui, "And again", Answer(call=call), Answer("Done without asking."))
    expect(reply_with(page, "Done without asking.")).to_be_visible()
    assert file.read_text(encoding="utf-8") == "again"


def test_on_a_phone_the_panel_is_a_sheet(page: Page, web_ui: ServedWebUi, tmp_path: Path) -> None:
    file = tmp_path / "from-the-phone.txt"
    page.set_viewport_size(PHONE)  # type: ignore[arg-type]
    open_page(page, web_ui)
    button(page, "New chat").click()
    ask_to_write(page, web_ui, file)
    sheet = page.get_by_role("dialog", name="Activity")

    for way in ("button", "Escape"):
        button(page, "Activity, 1 needs you").click()
        expect(sheet).to_be_visible()
        if way == "button":
            button(sheet, "Close activity").click()
        else:
            page.keyboard.press("Escape")
        expect(sheet).to_have_count(0)
    button(page, "Activity, 1 needs you").click()
    sheet.get_by_role("button", name=re.compile("^Allow once")).click()

    wait_until_stored(web_ui, "/approvals", [], lambda stored: stored["pending"])
    expect_toast(page, "On it. Hachi is working")
    button(sheet, "Close activity").click()
    expect(reply_with(page, "That is that.").last).to_be_visible()
    assert file.exists()
