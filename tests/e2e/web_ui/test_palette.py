"""What each command of the palette does."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from tests.e2e.web_ui.actions import button, message_box, open_page, reply_with, send, start_chat
from tests.e2e.web_ui.served import Answer

if TYPE_CHECKING:
    from playwright.sync_api import Page

    from tests.e2e.web_ui.served import ServedWebUi


def choose(page: Page, command: str) -> None:
    page.keyboard.press("ControlOrMeta+k")
    palette = page.get_by_role("dialog", name="Command palette")
    page.get_by_role("combobox", name="Search commands").fill(command)
    palette.get_by_role("option", name=re.compile(f"^{command}")).first.click()
    expect(palette).to_have_count(0)


@pytest.mark.parametrize(
    ("command", "address", "heading"),
    [
        ("Go to Work", "/work", "Work"),
        ("Go to The leash", "/approvals", "The leash"),
        ("Go to Memory", "/memory", "Memory"),
        ("Go to The library", "/skills", "The library"),
        ("Go to OG explorer", "/og", "OG explorer"),
        ("Go to Authoring", "/authoring", "Authoring"),
        ("Go to Integrations", "/integrations", "Integrations"),
        ("Go to Review", "/review", "Review"),
        ("Go to Settings", "/settings/general", "General"),
        ("Connect an account", "/integrations", "Integrations"),
        ("Watch a live run", "/run", ""),
        ("Tighten a spend limit", "/settings/spending", "Spending"),
    ],
)
def test_a_command_opens_its_page(
    page: Page, web_ui: ServedWebUi, command: str, address: str, heading: str
) -> None:
    open_page(page, web_ui)

    choose(page, command)

    expect(page).to_have_url(f"{web_ui.url}{address}")
    if heading:
        expect(page.get_by_role("heading", name=heading, level=1, exact=True)).to_be_visible()


@pytest.mark.parametrize("command", ["Start a new task", "Go to Home"])
def test_a_command_leads_to_the_chat(page: Page, web_ui: ServedWebUi, command: str) -> None:
    open_page(page, web_ui, "/work")
    choose(page, command)
    expect(message_box(page)).to_be_visible()


def test_a_routine_can_be_started_from_any_page(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/memory")
    web_ui.answers[:] = [Answer("Which inbox?")]

    choose(page, "Create a routine")

    expect(reply_with(page, "Which inbox?")).to_be_visible()
    assert "Every weekday at 8, summarize my inbox" in web_ui.model.last_chat["body"]


def test_the_setup_opens_again(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui)
    choose(page, "Re-run setup")
    expect(page.get_by_role("dialog", name="Set up Hachi")).to_be_visible()


def test_the_reconnecting_state_shows_and_ends(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui)
    # Any answer from the gateway ends it, so it can be over before the test looks.
    page.evaluate("""() => {
        const look = () => {
            window.wasShown ||= document.body.innerText.includes('Reconnecting to Hachi');
        };
        new MutationObserver(look).observe(document.body, { childList: true, subtree: true });
    }""")

    choose(page, "Preview the reconnecting state")

    page.wait_for_function("window.wasShown === true")
    expect(page.get_by_text("Reconnecting to Hachi")).to_be_hidden(timeout=20_000)


def test_the_palette_finds_what_was_said(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    send(page, web_ui, "Where is the marmalade kept?", Answer("In the pantry."))
    expect(reply_with(page, "In the pantry.")).to_be_visible()
    button(page, "New chat").click()

    page.keyboard.press("ControlOrMeta+k")
    page.get_by_role("combobox", name="Search commands").fill("marmalade")
    palette = page.get_by_role("dialog", name="Command palette")
    expect(palette.get_by_text("Said in conversations")).to_be_visible()
    palette.get_by_role("option", name=re.compile("marmalade")).first.click()

    expect(reply_with(page, "Where is the marmalade kept?")).to_be_visible()
