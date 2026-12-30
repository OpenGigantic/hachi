"""Accounts and MCP servers. No test reaches a real provider or signs in to one."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from tests.e2e.web_ui.actions import button, confirm, expect_toast, open_page, wait_until_stored
from tests.integration.mcp_server import LOCAL_SERVER

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from playwright.sync_api import Locator, Page

    from tests.e2e.web_ui.served import ServedWebUi

BOT_TOKEN = "123456:" + "A" * 35


def connector(name: str) -> Any:
    return lambda stored: next(row["configured"] for row in stored if row["id"] == name)


def servers(inventory: dict[str, Any]) -> dict[str, bool]:
    return {row["name"]: row["enabled"] for row in inventory["servers"]}


@pytest.fixture(autouse=True)
def _start_clean(web_ui: ServedWebUi) -> Iterator[None]:
    yield
    with web_ui.api() as api:
        api.delete("/integrations/telegram/credentials")
        for name in servers(web_ui.read("/runtime/mcp/inventory")):
            api.delete(f"/runtime/mcp/{name}")


def open_integrations(page: Page, web_ui: ServedWebUi) -> None:
    """Open the page, and wait for the cards, which move everything below them."""
    open_page(page, web_ui, "/integrations")
    expect(page.get_by_text("Telegram", exact=True)).to_be_visible()


def open_credentials(page: Page) -> Locator:
    # Opening the dialog asks the provider whether the stored credentials work.
    page.route(
        "**/api/integrations/*/credentials/test",
        lambda route: route.fulfill(json={"ok": True, "message": "The stand-in answered."}),
    )
    cards = page.locator("#hachi-main div").filter(has=page.get_by_text("Telegram", exact=True))
    card = cards.filter(has=page.get_by_role("button", name=re.compile("Configure|Update"))).last
    card.get_by_role("button", name=re.compile("^(Configure|Update credentials)$")).click()
    return page.get_by_role("dialog", name=re.compile("Telegram"))


def test_credentials_are_stored_and_cleared(page: Page, web_ui: ServedWebUi) -> None:
    open_integrations(page, web_ui)

    dialog = open_credentials(page)
    dialog.get_by_label("Bot Token").fill(BOT_TOKEN)
    button(dialog, "Cancel").click()
    expect(dialog).to_have_count(0)
    assert connector("telegram")(web_ui.read("/integrations")) is False

    dialog = open_credentials(page)
    field = dialog.get_by_label("Bot Token")
    expect(field).to_have_attribute("type", "password")
    field.fill(BOT_TOKEN)
    button(dialog, "Show value").click()
    expect(field).to_have_attribute("type", "text")
    button(dialog, "Save credentials").click()

    expect(dialog).to_have_count(0)
    wait_until_stored(web_ui, "/integrations", True, connector("telegram"))
    assert BOT_TOKEN not in str(web_ui.read("/integrations"))
    page.reload()
    expect(button(page, "Update credentials")).to_be_visible()

    dialog = open_credentials(page)
    button(dialog, "Test connection").click()
    expect(dialog.get_by_text("The stand-in answered.").first).to_be_visible()
    button(dialog, "Close dialog").click()

    # The first press asks, and the second one clears.
    button(page, "Clear credentials").click()
    assert connector("telegram")(web_ui.read("/integrations")) is True
    confirm(page)
    wait_until_stored(web_ui, "/integrations", False, connector("telegram"))


def test_an_account_without_a_client_offers_no_sign_in(page: Page, web_ui: ServedWebUi) -> None:
    open_integrations(page, web_ui)
    waiting = page.get_by_role("button", name="Needs setup")
    expect(waiting.first).to_be_disabled()
    expect(button(page, "Connect with OAuth")).to_have_count(0)


def test_an_mcp_server_is_added_switched_off_and_on_and_removed(
    page: Page, web_ui: ServedWebUi, tmp_path: Path
) -> None:
    program = tmp_path / "server.py"
    program.write_text(LOCAL_SERVER, encoding="utf-8")
    open_integrations(page, web_ui)

    button(page, "Add MCP server").click()
    dialog = page.get_by_role("dialog", name="Add MCP server")
    button(dialog, "Register server").click()
    expect(dialog.get_by_role("alert").first).to_be_visible()
    dialog.get_by_label("Server name").fill("shop")
    dialog.get_by_label("Command").select_option("python3")
    dialog.get_by_label("Args").fill(str(program))
    dialog.get_by_role("textbox", name="Environment variable key").fill("SHOP_MODE")
    dialog.get_by_role("textbox", name="Environment variable value").fill("test")
    button(dialog, "Add environment variable").click()
    expect(button(dialog, "Remove env var SHOP_MODE")).to_be_visible()
    button(dialog, "Register server").click()

    expect_toast(page, 'MCP server "shop" registered')
    expect(dialog).to_have_count(0)
    wait_until_stored(web_ui, "/runtime/mcp/inventory", {"shop": True}, servers)
    # The server starts with the next conversation, and the page then counts its tools.
    with web_ui.api() as api:
        body = {"client_id": "test", "surface": "web", "protocol_version": "1.0"}
        api.post("/sessions", json=body).raise_for_status()
    wait_until_stored(
        web_ui, "/runtime/mcp/inventory", 1, lambda inventory: inventory["total_tool_count"]
    )
    page.reload()

    switch = page.get_by_role("switch", name=re.compile("shop"))
    for is_on in (False, True):
        switch.evaluate("(input) => input.click()")
        expect(switch).to_be_checked(checked=is_on)
        wait_until_stored(web_ui, "/runtime/mcp/inventory", {"shop": is_on}, servers)

    button(page, "Remove shop").click()
    assert servers(web_ui.read("/runtime/mcp/inventory")) == {"shop": True}
    button(page, "Confirm remove shop").click()
    expect_toast(page, "Removed shop")
    wait_until_stored(web_ui, "/runtime/mcp/inventory", {}, servers)


def test_leaving_the_mcp_dialog_adds_nothing(page: Page, web_ui: ServedWebUi) -> None:
    open_integrations(page, web_ui)
    dialog = page.get_by_role("dialog", name="Add MCP server")
    for way in ("Close dialog", "Cancel", "Escape"):
        button(page, "Add MCP server").click()
        dialog.get_by_label("Server name").fill("shop")
        if way == "Escape":
            page.keyboard.press("Escape")
        else:
            button(dialog, way).click()
        expect(dialog).to_have_count(0)
    assert servers(web_ui.read("/runtime/mcp/inventory")) == {}
