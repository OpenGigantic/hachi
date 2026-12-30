"""Routines and past work: the tabs, the details, and what each button changes."""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Any

from playwright.sync_api import expect

from tests.e2e.web_ui.actions import (
    button,
    message_box,
    open_page,
    reply_with,
    send,
    start_chat,
    wait_until_stored,
)
from tests.e2e.web_ui.served import Answer

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

    from tests.e2e.web_ui.served import ServedWebUi

TABS = ["Active", "Routines", "History", "Needs attention", "Spend"]


def create_routine(page: Page, web_ui: ServedWebUi) -> str:
    """Let the model create a routine in the chat, as a person does, and return its name."""
    name = f"Tidy {uuid.uuid4().hex[:6]}"
    routine = {"name": name, "task": "Tidy the desk", "kind": "cron", "cron": "0 8 * * *"}
    start_chat(page, web_ui)
    call = Answer(call={"name": "create_schedule", "input": routine})
    send(page, web_ui, "Every day at 8, tidy the desk", call, Answer("It is set up."))
    expect(reply_with(page, "It is set up.")).to_be_visible()
    return name


def open_routine(page: Page, name: str) -> Locator:
    page.get_by_role("navigation", name="Main").get_by_role("link", name="Work").click()
    page.get_by_role("tab", name=re.compile("^Routines")).click()
    page.get_by_role("button", name=re.compile(name)).first.click()
    return page.get_by_role("dialog", name=name)


def find(name: str) -> Any:
    def _pick(stored: dict[str, Any]) -> Any:
        rows = [row for row in stored["schedules"] if row["name"] == name]
        return rows[0] if rows else None

    return _pick


def test_a_routine_is_paused_resumed_and_deleted(page: Page, web_ui: ServedWebUi) -> None:
    name = create_routine(page, web_ui)
    pick = find(name)
    assert pick(web_ui.read("/schedules"))["cron"] == "0 8 * * *"
    details = open_routine(page, name)
    expect(details).to_contain_text("every day at 08:00")

    # The details close after each change.
    button(details, "Pause").click()
    expect(details).to_have_count(0)
    wait_until_stored(web_ui, "/schedules", False, lambda stored: pick(stored)["enabled"])
    button(open_routine(page, name), "Resume").click()
    expect(details).to_have_count(0)
    wait_until_stored(web_ui, "/schedules", True, lambda stored: pick(stored)["enabled"])
    open_routine(page, name)

    button(details, "Delete").click()
    button(details, "Cancel").click()
    assert pick(web_ui.read("/schedules"))
    button(details, "Delete").click()
    button(details, "Yes, delete").click()
    wait_until_stored(web_ui, "/schedules", None, pick)
    expect(page.get_by_role("button", name=re.compile(name))).to_have_count(0)


def test_a_routine_runs_when_you_say_so(page: Page, web_ui: ServedWebUi) -> None:
    name = create_routine(page, web_ui)
    details = open_routine(page, name)

    web_ui.answers[:] = [Answer("The desk is tidy.")]
    button(details, "Run now").click()

    wait_until_stored(web_ui, "/schedules", 1, lambda stored: find(name)(stored)["run_count"])
    assert "Tidy the desk" in str([request["body"] for request in web_ui.model.requests[-3:]])


def test_the_details_close(page: Page, web_ui: ServedWebUi) -> None:
    name = create_routine(page, web_ui)
    details = open_routine(page, name)

    button(details, "Close detail panel").click()
    expect(details).to_have_count(0)
    page.get_by_role("button", name=re.compile(name)).first.press("Enter")
    expect(details).to_be_visible()
    page.keyboard.press("Escape")
    expect(details).to_have_count(0)


def test_the_tabs_work_with_the_mouse_and_the_arrow_keys(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/work")
    tabs = page.get_by_role("tablist", name="Work filters")
    for name in TABS:
        tab = tabs.get_by_role("tab", name=re.compile(f"^{name}"))
        tab.click()
        expect(tab).to_have_attribute("aria-selected", "true")
        expect(page.get_by_role("tabpanel", name=re.compile(f"^{name}"))).to_be_visible()

    page.keyboard.press("ArrowRight")
    expect(tabs.get_by_role("tab").first).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowLeft")
    expect(tabs.get_by_role("tab").last).to_have_attribute("aria-selected", "true")


def test_new_work_starts_in_the_chat(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/work")
    button(page, "New task").click()
    expect(message_box(page)).to_be_visible()

    page.get_by_role("navigation", name="Main").get_by_role("link", name="Work").click()
    page.get_by_role("tab", name=re.compile("^Needs attention")).click()
    button(page, "set up a routine").click()
    # It waits for the rest of the sentence.
    expect(message_box(page)).to_have_value(re.compile("^Every weekday at 8:00, "))
