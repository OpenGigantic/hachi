"""MCP servers that the gateway reaches over the network, with stand-ins on this computer."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from tests.e2e.web_ui.actions import (
    button,
    expect_toast,
    open_page,
    reply_with,
    send,
    start_chat,
    wait_until_stored,
)
from tests.e2e.web_ui.served import Answer
from tests.integration.mcp_server import running_mcp_server

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Locator, Page

    from tests.e2e.web_ui.served import ServedWebUi

SECRET = "Bearer key-of-the-shop"


def servers(inventory: dict[str, Any]) -> dict[str, tuple[str, str]]:
    return {row["name"]: (row["transport"], row["status"]) for row in inventory["servers"]}


@pytest.fixture(autouse=True)
def _remove_every_server(web_ui: ServedWebUi) -> Iterator[None]:
    yield
    with web_ui.api() as api:
        for name in servers(web_ui.read("/runtime/mcp/inventory")):
            api.delete(f"/runtime/mcp/{name}").raise_for_status()
        for name in web_ui.read("/runtime/secrets")["names"]:
            api.delete(f"/runtime/secrets/{name}").raise_for_status()


def open_dialog(page: Page, web_ui: ServedWebUi, transport: str) -> Locator:
    open_page(page, web_ui, "/integrations")
    expect(page.get_by_text("Telegram", exact=True)).to_be_visible()
    button(page, "Add MCP server").click()
    dialog = page.get_by_role("dialog", name="Add MCP server")
    button(dialog, transport).click()
    return dialog


def add_header(dialog: Locator, name: str, value: str) -> None:
    dialog.get_by_role("textbox", name="Request header name").fill(name)
    dialog.get_by_role("textbox", name="Request header value").fill(value)
    button(dialog, "Add header").click()
    expect(button(dialog, f"Remove header {name}")).to_be_visible()


@pytest.mark.parametrize("transport", ["http", "sse"])
def test_a_tool_of_a_remote_server_runs_in_a_conversation(
    page: Page, web_ui: ServedWebUi, browser_name: str, transport: str
) -> None:
    name = f"shop-{transport}-{browser_name}"
    with running_mcp_server(has_stream=transport == "sse") as shop:
        dialog = open_dialog(page, web_ui, transport)
        dialog.get_by_label("Server name").fill(name)
        dialog.get_by_label("URL").fill(shop.url)
        add_header(dialog, "X-Mistake", "never sent")
        button(dialog, "Remove header X-Mistake").click()
        add_header(dialog, "Authorization", SECRET)
        button(dialog, "Register server").click()

        expect_toast(page, f'MCP server "{name}" registered')
        expect(dialog).to_have_count(0)
        # The key is kept apart from the settings.
        settings = (web_ui.home / ".config/hachi/settings.toml").read_text("utf-8")
        assert shop.url in settings
        assert SECRET not in settings
        assert "X-Mistake" not in settings

        start_chat(page, web_ui)
        call = Answer(call={"name": f"{name}_read_item", "input": {"x": "tea"}})
        send(page, web_ui, "What does tea cost?", call, Answer("Two euros."))
        allow = button(page.locator("#hachi-main"), "Allow once").first
        expect(allow.or_(reply_with(page, "Two euros.")).first).to_be_visible()
        if allow.is_visible():
            allow.click()

        expect(reply_with(page, "Two euros.")).to_be_visible()
        assert shop.calls_run == ["read_item"]
        assert set(shop.authorizations) == {SECRET}
        assert "read_item says hello" in web_ui.model.last_chat["body"]
        wait_until_stored(web_ui, "/runtime/mcp/inventory", {name: (transport, "ready")}, servers)

        page.get_by_role("navigation", name="Main").get_by_role("link", name="Integrations").click()
        row = page.locator("#hachi-main div").filter(has=button(page, f"Remove {name}")).last
        expect(row.get_by_text("connected", exact=True)).to_be_visible()
        # The operator also sees what the server offers.
        page.get_by_role("switch", name="Operator view").evaluate("(input) => input.click()")
        expect(page.get_by_text("read_item", exact=False).first).to_be_visible()

        with web_ui.api() as api:
            api.delete(f"/runtime/mcp/{name}").raise_for_status()


@pytest.mark.parametrize("transport", ["http", "sse"])
def test_an_address_that_cannot_be_used_is_refused(
    page: Page, web_ui: ServedWebUi, transport: str
) -> None:
    dialog = open_dialog(page, web_ui, transport)
    dialog.get_by_label("Server name").fill("shop")

    for address, reason in (
        ("", "URL is required"),
        ("not an address", "Enter a valid URL"),
        ("ftp://127.0.0.1/mcp", "must be an http/https URL"),
        ("http://192.168.0.1/mcp", re.compile("private|not allowed|non-public")),
    ):
        dialog.get_by_label("URL").fill(address)
        button(dialog, "Register server").click()
        expect(dialog.get_by_role("alert").filter(has_text=reason)).to_be_visible()

    assert servers(web_ui.read("/runtime/mcp/inventory")) == {}


def test_a_server_that_does_not_answer_says_so(page: Page, web_ui: ServedWebUi) -> None:
    dialog = open_dialog(page, web_ui, "http")
    dialog.get_by_label("Server name").fill("gone")
    dialog.get_by_label("URL").fill("http://127.0.0.1:1/mcp")
    button(dialog, "Register server").click()
    expect(dialog).to_have_count(0)

    start_chat(page, web_ui)
    send(page, web_ui, "Hello", Answer("Hi."))
    expect(reply_with(page, "Hi.")).to_be_visible()

    page.get_by_role("navigation", name="Main").get_by_role("link", name="Integrations").click()
    expect(page.get_by_text("can't reach")).to_be_visible(timeout=20_000)
