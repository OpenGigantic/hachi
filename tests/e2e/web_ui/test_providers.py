"""AI providers: testing a connection, and what goes along with each request."""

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
from tests.e2e.web_ui.served import PUBLIC_SERVER, Answer

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Locator, Page

    from tests.e2e.web_ui.served import ServedWebUi

NAME = "team-server"
KEY = "key-of-the-team"
MODELS = {"/v1/models": {"data": [{"id": "small-model"}, {"id": "large-model"}]}}


@pytest.fixture(autouse=True)
def _put_everything_back(web_ui: ServedWebUi) -> Iterator[None]:
    routing = web_ui.read("/config/routing")
    [primary] = [row for row in providers(web_ui) if row["name"] == "__primary__"]
    yield
    web_ui.model.pages = {}
    web_ui.model.raw = None
    with web_ui.api() as api:
        for name in web_ui.read("/config")["providers"]:
            api.delete(f"/config/providers/{name}").raise_for_status()
        api.put("/config/providers/__primary__", json=primary).raise_for_status()
        models = {row["name"]: row["models"] for row in routing["capabilities"]}
        body = {"default_model": routing["default_model"], "capabilities": models}
        api.put("/config/routing", json=body).raise_for_status()


def providers(web_ui: ServedWebUi) -> list[dict[str, Any]]:
    stored: list[dict[str, Any]] = web_ui.read("/config/providers")["providers"]
    return stored


def saved(web_ui: ServedWebUi) -> dict[str, Any]:
    return next(row for row in providers(web_ui) if row["name"] == NAME)


def open_providers(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/settings")
    sections = page.get_by_role("navigation", name="Settings sections")
    sections.get_by_role("link", name="Models", exact=True).click()
    expect(button(page, "Add provider")).to_be_visible()


def open_dialog(page: Page, web_ui: ServedWebUi, kind: str) -> Locator:
    open_providers(page, web_ui)
    button(page, "Add provider").click()
    dialog = page.get_by_role("dialog", name="Add a provider")
    dialog.get_by_role("button", name=kind).click()
    dialog.get_by_label("Name", exact=True).fill(NAME)
    return dialog


def card_of(page: Page, name: str) -> Locator:
    cards = page.locator("#hachi-main div").filter(has=page.get_by_text(name, exact=True))
    return cards.filter(has=button(page, "Test")).last


def add_header(dialog: Locator, name: str, value: str) -> None:
    button(dialog, "Add header").click()
    dialog.get_by_role("textbox", name="Header name").last.fill(name)
    dialog.get_by_role("textbox", name="Header value").last.fill(value)


def fill_in_the_team_server(dialog: Locator) -> None:
    dialog.get_by_label("Base URL").fill(PUBLIC_SERVER)
    dialog.get_by_label("API key", exact=True).fill(KEY)
    button(dialog, "Advanced").click()
    add_header(dialog, "X-Tenant", "team-7")


def test_a_test_finds_the_models_and_every_request_has_the_headers(
    page: Page, web_ui: ServedWebUi
) -> None:
    web_ui.model.pages = MODELS
    dialog = open_dialog(page, web_ui, "OpenAI / compatible")
    fill_in_the_team_server(dialog)
    add_header(dialog, "X-Mistake", "never sent")
    button(dialog, "Remove header").last.click()

    button(dialog, "Test connection").click()
    expect(dialog.get_by_text("Connected · 2 models available")).to_be_visible()
    probe = web_ui.model.requests[-1]
    assert (probe["key"], probe["tenant"]) == (KEY, "team-7")

    # The models that it has can be picked, or typed.
    button(dialog, "Enter a model id manually").click()
    button(dialog, "Pick from 2 available models").click()
    dialog.get_by_label("Default model (optional)").select_option("small-model")
    allowed = dialog.get_by_label("Allowed models (comma-separated, blank = all)")
    allowed.fill("small-model, large-model")
    button(dialog, "Add provider").click()

    expect_toast(page, "Provider added")
    stored = saved(web_ui)
    assert stored["model"] == "small-model"
    assert stored["allowed_models"] == ["small-model", "large-model"]
    assert stored["headers"] == {"X-Tenant": "***"}
    assert web_ui.read("/config/models/all")[NAME] == ["small-model", "large-model"]

    # Chats with a model of this provider now go there.
    page.get_by_role("combobox", name="Default model").select_option("large-model")
    button(page, "Save routing").click()
    expect(page.get_by_text("Routing saved")).to_be_visible()
    start_chat(page, web_ui)
    send(page, web_ui, "Who are you?", Answer("The large one."))
    expect(reply_with(page, "The large one.")).to_be_visible()
    chat = web_ui.model.last_chat
    assert (chat["model"], chat["key"], chat["tenant"]) == ("large-model", KEY, "team-7")


def test_an_edit_keeps_the_key_and_the_hidden_header(page: Page, web_ui: ServedWebUi) -> None:
    web_ui.model.pages = MODELS
    dialog = open_dialog(page, web_ui, "OpenAI / compatible")
    fill_in_the_team_server(dialog)
    button(dialog, "Add provider").click()
    expect(dialog).to_have_count(0)

    button(card_of(page, NAME), "Edit").click()
    editor = page.get_by_role("dialog", name=f"Edit {NAME}")
    button(editor, "Advanced").click()
    expect(editor.get_by_role("textbox", name="Header value")).to_have_value("***")
    editor.get_by_label("Allowed models (comma-separated, blank = all)").fill("small-model")
    button(editor, "Test connection").click()
    expect(editor.get_by_text("Connected · 2 models available")).to_be_visible()
    button(editor, "Save changes").click()

    expect(editor).to_have_count(0)
    wait_until_stored(
        web_ui,
        "/config/providers",
        ["small-model"],
        lambda _stored: saved(web_ui)["allowed_models"],
    )
    card = card_of(page, NAME)
    expect(card.get_by_text("Not tested")).to_be_visible()
    web_ui.model.requests.clear()
    button(card, "Test").click()
    expect(card.get_by_text("Connected", exact=True)).to_be_visible()
    [request] = [r for r in web_ui.model.requests if r["body"].endswith("/v1/models")]
    assert (request["key"], request["tenant"]) == (KEY, "team-7")


def test_a_refused_key_says_so_in_the_dialog_and_on_the_card(
    page: Page, web_ui: ServedWebUi
) -> None:
    web_ui.model.raw = (401, {}, "{}")
    dialog = open_dialog(page, web_ui, "OpenAI / compatible")
    fill_in_the_team_server(dialog)

    button(dialog, "Test connection").click()
    expect(dialog.get_by_text("HTTP 401")).to_be_visible()
    # It can be saved all the same.
    button(dialog, "Add provider").click()
    expect(dialog).to_have_count(0)
    card = card_of(page, NAME)
    button(card, "Test").click()

    expect(card.get_by_text("Connection failed")).to_be_visible()
    expect(card.get_by_text("HTTP 401")).to_be_visible()


@pytest.mark.parametrize("ending", ["", "/v1"])
def test_a_local_ollama_is_tested_in_the_dialog_and_on_the_card(
    page: Page, web_ui: ServedWebUi, ending: str
) -> None:
    web_ui.model.pages = {"/api/tags": {"models": [{"name": "llama3.1:8b"}]}}
    dialog = open_dialog(page, web_ui, "Ollama (local)")
    expect(dialog.get_by_label("API key", exact=True)).to_have_count(0)
    dialog.get_by_label("Base URL").fill(f"{web_ui.model.url}{ending}")

    button(dialog, "Test connection").click()
    expect(dialog.get_by_text("Connected · 1 model available")).to_be_visible()
    dialog.get_by_label("Default model (optional)").select_option("llama3.1:8b")
    button(dialog, "Add provider").click()

    expect(dialog).to_have_count(0)
    assert saved(web_ui)["model"] == "llama3.1:8b"
    card = card_of(page, NAME)
    button(card, "Test").click()
    expect(card.get_by_text("Connected", exact=True)).to_be_visible()


def test_the_primary_provider_can_be_changed(page: Page, web_ui: ServedWebUi) -> None:
    open_providers(page, web_ui)
    button(page, "Edit").first.click()
    editor = page.get_by_role("dialog", name="Edit primary provider")

    editor.get_by_label("Default model (optional)").fill("another-model")
    button(editor, "Save changes").click()

    expect_toast(page, "Provider updated")
    assert web_ui.read("/config")["provider"]["model"] == "another-model"


def test_what_is_missing_is_named_before_anything_is_saved(page: Page, web_ui: ServedWebUi) -> None:
    dialog = open_dialog(page, web_ui, "OpenAI / compatible")
    dialog.get_by_label("Base URL").fill("")
    button(dialog, "Add provider").click()
    expect(dialog.get_by_text("This provider needs a base URL.")).to_be_visible()

    # Another service starts without what belonged to this one.
    dialog.get_by_label("API key", exact=True).fill(KEY)
    dialog.get_by_role("button", name="Anthropic").click()
    expect(dialog.get_by_label("API key", exact=True)).to_have_value("")
    expect(dialog.get_by_label("Base URL")).to_have_count(0)
    dialog.get_by_label("Name", exact=True).fill("")
    button(dialog, "Add provider").click()
    expect(dialog.get_by_text("Give this connection a name.")).to_be_visible()
    assert [row["name"] for row in providers(web_ui)] == ["__primary__"]


@pytest.mark.parametrize("way", ["Close", "Cancel", "Escape"])
def test_leaving_the_dialog_adds_nothing(page: Page, web_ui: ServedWebUi, way: str) -> None:
    dialog = open_dialog(page, web_ui, re.escape("OpenRouter"))
    dialog.get_by_label("API key", exact=True).fill(KEY)

    if way == "Escape":
        page.keyboard.press("Escape")
    else:
        button(dialog, way).click()

    expect(dialog).to_have_count(0)
    assert [row["name"] for row in providers(web_ui)] == ["__primary__"]
