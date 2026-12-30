"""The setup wizard: each step, leaving it, and what it stores at the end."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from tests.e2e.web_ui.actions import button, expect_toast, open_page, wait_until_stored

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page, Route

    from tests.e2e.web_ui.served import ServedWebUi

KEY = "sk-ant-" + "x" * 100
PROBE = "**/api/config/providers/probe"


def open_wizard(page: Page, web_ui: ServedWebUi) -> Locator:
    open_page(page, web_ui, "/settings")
    button(page, "Run setup").click()
    wizard = page.get_by_role("dialog", name="Set up Hachi")
    expect(wizard.get_by_text("A good dog, on your machine")).to_be_visible()
    return wizard


def test_the_wizard_stores_the_safety_level_at_the_end(page: Page, web_ui: ServedWebUi) -> None:
    wizard = open_wizard(page, web_ui)
    before = web_ui.read("/config")

    button(wizard, "Get started").click()
    expect(wizard.get_by_text("Connect an AI provider")).to_be_visible()
    button(wizard, "Next").click()  # The provider that is already set stays.
    level = wizard.get_by_role("radio", name=re.compile("^Guarded"))
    level.click()
    expect(level).to_be_checked()
    button(wizard, "Next").click()
    expect(wizard.get_by_text("Connect your accounts")).to_be_visible()
    button(wizard, "Next").click()
    expect(wizard.get_by_text("Your first routine")).to_be_visible()
    # Nothing is stored before the last step.
    assert web_ui.read("/config") == before
    button(wizard, "Finish").click()

    expect_toast(page, "All set. Hachi is on watch")
    expect(wizard).to_have_count(0)
    after = web_ui.read("/config")
    assert after["permissions"]["tier"] == "sandbox"
    assert after["provider"] == before["provider"]
    with web_ui.api() as api:
        api.put("/config/permissions", json={"permissions": {"tier": "guided"}}).raise_for_status()


def test_skipping_every_step_changes_nothing_but_finishes(page: Page, web_ui: ServedWebUi) -> None:
    wizard = open_wizard(page, web_ui)
    before = web_ui.read("/config")

    for _step in range(4):
        button(wizard, "Skip").click()
    button(wizard, "Finish").click()

    expect_toast(page, "All set. Hachi is on watch")
    assert web_ui.read("/config")["permissions"]["tier"] == before["permissions"]["tier"]
    assert web_ui.read("/config")["provider"] == before["provider"]


@pytest.mark.parametrize("way", ["Set up later", "Close setup wizard", "Escape"])
def test_leaving_the_wizard_stores_nothing(page: Page, web_ui: ServedWebUi, way: str) -> None:
    before = (web_ui.read("/config"), web_ui.read("/setup"))
    wizard = open_wizard(page, web_ui)
    button(wizard, "Get started").click()
    expect(wizard.get_by_text("Connect an AI provider")).to_be_visible()

    if way == "Escape":
        page.keyboard.press("Escape")
    else:
        button(wizard, way).click()

    expect(wizard).to_have_count(0)
    assert (web_ui.read("/config"), web_ui.read("/setup")) == before


def test_back_returns_to_the_step_before(page: Page, web_ui: ServedWebUi) -> None:
    wizard = open_wizard(page, web_ui)
    button(wizard, "Get started").click()
    button(wizard, "Next").click()
    expect(wizard.get_by_text("Choose a safety level")).to_be_visible()

    button(wizard, "Back").click()

    expect(wizard.get_by_text("Connect an AI provider")).to_be_visible()


def test_a_key_has_to_pass_the_check(page: Page, web_ui: ServedWebUi) -> None:
    """The check would ask Anthropic, so a stand-in answers it."""
    probes: list[str] = []

    def answer(route: Route) -> None:
        probes.append(json.loads(route.request.post_data or "{}")["api_key"])
        is_first = len(probes) == 1
        detail = "HTTP 401" if is_first else "ok"
        route.fulfill(json={"ok": not is_first, "detail": detail, "models": []})

    page.route(PROBE, answer)
    wizard = open_wizard(page, web_ui)
    button(wizard, "Get started").click()
    field = wizard.get_by_role("textbox").or_(wizard.locator("input[type=password]"))

    field.fill("too-short")
    button(wizard, "Validate").click()
    expect(button(wizard, "Next")).to_be_disabled()
    assert probes == []

    field.fill(KEY)
    button(wizard, "Validate").click()
    expect(wizard.get_by_text("The server refused this key.")).to_be_visible()
    expect(button(wizard, "Next")).to_be_disabled()
    field.fill(KEY + "y")
    button(wizard, "Validate").click()
    expect(button(wizard, "Next")).to_be_enabled()
    assert probes == [KEY, KEY + "y"]

    # Leaving now must not store the key.
    button(wizard, "Set up later").click()
    wait_until_stored(web_ui, "/config", "ollama", lambda config: config["provider"]["kind"])
