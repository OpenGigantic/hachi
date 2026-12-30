"""What Hachi remembers: adding, changing, forgetting, and finding facts."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from tests.e2e.web_ui.actions import (
    button,
    expect_toast,
    open_page,
    send,
    start_chat,
    wait_for_reply,
    wait_until_stored,
)
from tests.e2e.web_ui.served import Answer, serve

if TYPE_CHECKING:
    from pathlib import Path

    from playwright.sync_api import Browser, Locator, Page

    from tests.e2e.web_ui.served import ServedWebUi


def stored_texts(memory: dict) -> list[str]:
    return sorted(fact["text"] for group in memory["groups"] for fact in group["facts"])


@pytest.fixture(autouse=True)
def _forget_everything(web_ui: ServedWebUi) -> None:
    with web_ui.api() as api:
        for group in web_ui.read("/memory")["groups"]:
            for fact in group["facts"]:
                api.delete(f"/memory/facts/{fact['id']}").raise_for_status()


def remember(web_ui: ServedWebUi, *texts: str) -> None:
    with web_ui.api() as api:
        for text in texts:
            body = {"group": "user_profile", "text": text}
            saved = api.post("/memory/facts", json=body).raise_for_status().json()
            assert saved["id"], saved


def card_of(page: Page, text: str) -> Locator:
    """Return the smallest part of the page that has this fact and its buttons."""
    cards = page.locator("#hachi-main div").filter(has=page.get_by_text(text, exact=True))
    return cards.filter(has=page.get_by_role("button", name="Edit fact")).last


@pytest.mark.parametrize(
    ("collection", "group"),
    [
        ("About me", "user_profile"),
        ("Core memory", "core_memory"),
        ("Agent profile", "agent_profile"),
    ],
)
def test_a_fact_is_added_to_its_collection(
    page: Page, web_ui: ServedWebUi, collection: str, group: str
) -> None:
    open_page(page, web_ui, "/memory")

    button(page, "Add a fact").first.click()
    page.get_by_role("combobox", name="Collection").select_option(collection)
    page.get_by_role("textbox", name="Fact").fill("The tea is in the tin")
    button(page, "Save fact").click()

    expect_toast(page, "Saved. Hachi remembers it")
    expect(page.get_by_text("The tea is in the tin", exact=True)).to_be_visible()
    groups = {item["id"]: item["facts"] for item in web_ui.read("/memory")["groups"]}
    assert [fact["text"] for fact in groups[group]] == ["The tea is in the tin"]


def test_a_fact_that_is_not_saved_is_not_kept(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/memory")
    button(page, "Add a fact").first.click()
    field = page.get_by_role("textbox", name="Fact")
    field.fill("Never mind")

    button(page, "Cancel").click()

    expect(field).to_have_count(0)
    assert stored_texts(web_ui.read("/memory")) == []


def test_an_edited_fact_replaces_the_old_one(page: Page, web_ui: ServedWebUi) -> None:
    remember(web_ui, "The bins go out on Monday")
    open_page(page, web_ui, "/memory")
    card = card_of(page, "The bins go out on Monday")
    card.hover()

    button(card, "Edit fact").click()
    page.get_by_role("textbox", name="Edit memory fact").fill("The bins go out on Tuesday")
    button(page, "Save").click()

    expect(page.get_by_text("The bins go out on Tuesday", exact=True)).to_be_visible()
    expect(page.get_by_text("The bins go out on Monday", exact=True)).to_have_count(0)
    wait_until_stored(web_ui, "/memory", ["The bins go out on Tuesday"], stored_texts)


def test_a_deleted_fact_can_be_brought_back(page: Page, web_ui: ServedWebUi) -> None:
    remember(web_ui, "The key is under the mat", "The cat is called Miso")
    open_page(page, web_ui, "/memory")
    card = card_of(page, "The key is under the mat")
    dialog = page.get_by_role("dialog", name="Delete this fact?")

    button(card, "Delete fact").click()
    button(dialog, "Cancel").click()
    expect(dialog).to_have_count(0)
    assert len(stored_texts(web_ui.read("/memory"))) == 2

    button(card, "Delete fact").click()
    with page.expect_response(re.compile("/api/memory$")):
        button(dialog, "Delete").click()
    expect_toast(page, "Fact forgotten")
    expect(page.get_by_text("The key is under the mat", exact=True)).to_have_count(0)
    wait_until_stored(web_ui, "/memory", ["The cat is called Miso"], stored_texts)

    button(page, "Undo").click()
    expect(page.get_by_text("The key is under the mat", exact=True)).to_be_visible()
    both = ["The cat is called Miso", "The key is under the mat"]
    wait_until_stored(web_ui, "/memory", both, stored_texts)


# Holds back what the page reads next from /api/memory until the page has saved a fact again.
HOLD_THE_NEXT_RELOAD = """
const original = window.fetch;
let release;
window.fetch = async (address, options) => {
  const answer = await original(address, options);
  if (options?.method === 'POST' && String(address).endsWith('/memory/facts')) release?.();
  if (window.holdNext && String(address).endsWith('/api/memory')) {
    window.holdNext = false;
    // The reload after the undo starts right after its answer, so wait a moment longer.
    await new Promise((done) => { release = () => setTimeout(done, 300); });
  }
  return answer;
};
"""


def test_a_quick_undo_shows_the_fact_again(page: Page, web_ui: ServedWebUi) -> None:
    remember(web_ui, "The key is under the mat", "The cat is called Miso")
    page.add_init_script(HOLD_THE_NEXT_RELOAD)
    open_page(page, web_ui, "/memory")
    button(card_of(page, "The key is under the mat"), "Delete fact").click()
    page.evaluate("window.holdNext = true")

    button(page.get_by_role("dialog", name="Delete this fact?"), "Delete").click()
    button(page, "Undo").click()

    both = ["The cat is called Miso", "The key is under the mat"]
    wait_until_stored(web_ui, "/memory", both, stored_texts)
    expect(page.get_by_text("The key is under the mat", exact=True)).to_be_visible()


def test_the_search_narrows_the_list(page: Page, web_ui: ServedWebUi) -> None:
    remember(web_ui, "Tea is better than coffee", "The cat is called Miso")
    open_page(page, web_ui, "/memory")
    search = page.get_by_role("textbox", name="Search memory")

    search.fill("miso")
    expect(page.get_by_text("The cat is called Miso", exact=True)).to_be_visible()
    expect(page.get_by_text("Tea is better than coffee", exact=True)).to_have_count(0)

    search.fill("nothing like it")
    expect(page.get_by_text(re.compile("^No memories match"))).to_be_visible()


def test_a_question_finds_the_closest_facts(page: Page, web_ui: ServedWebUi) -> None:
    remember(web_ui, "The office door code is on the blue card")
    open_page(page, web_ui, "/memory")
    question = page.get_by_role("form", name="Ask memory anything")

    question.get_by_role("textbox").fill("door code")
    button(question, "Recall").click()

    expect(page.get_by_text("Closest matches")).to_be_visible()
    # The card of the fact has the same text.
    expect(page.get_by_text("The office door code is on the blue card")).to_have_count(2)


def test_a_fact_from_a_conversation_leads_back_to_it(page: Page, web_ui: ServedWebUi) -> None:
    said = "The billing service deploys on Thursdays, please keep that in mind."
    start_chat(page, web_ui)
    send(page, web_ui, said, Answer("Noted."))
    wait_for_reply(page)
    # The stand-in for the model learns this from any message.
    fact = "The billing service deploys on Thursdays."
    wait_until_stored(web_ui, "/memory", [fact], stored_texts)

    page.get_by_role("navigation", name="Main").get_by_role("link", name="Memory").click()
    page.get_by_role("button", name=f"Why Hachi knows this: {fact}").click()
    expect(page.get_by_text(said)).to_be_visible()
    page.get_by_role("link", name="Open the conversation").click()

    expect(page.locator("#hachi-main p").filter(has_text=said)).to_be_visible()


def test_the_history_shows_the_conversations(page: Page, web_ui: ServedWebUi) -> None:
    web_ui.model.title = "A talk for the history"
    start_chat(page, web_ui)
    send(page, web_ui, "Hello", Answer("Hi."))
    expect(
        page.get_by_role("button", name="A talk for the history: switch conversation")
    ).to_be_visible()

    page.get_by_role("navigation", name="Main").get_by_role("link", name="Memory").click()
    tab = button(page, "Audit and history")
    tab.click()

    expect(tab).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_role("heading", name="Conversation history")).to_be_visible()
    expect(page.get_by_text("A talk for the history").first).to_be_visible()


def test_facts_are_still_there_after_a_restart(browser: Browser, tmp_path: Path) -> None:
    """The desktop app starts the gateway anew each time, and nobody has said anything yet."""
    body = {"client_id": "test", "surface": "web", "protocol_version": "1.0"}
    with serve(tmp_path) as before, before.api() as api:
        api.post("/sessions", json=body).raise_for_status()
        remember(before, "The cat is called Miso")
        assert stored_texts(before.read("/memory")) == ["The cat is called Miso"]

    page = browser.new_context().new_page()
    with serve(tmp_path) as web_ui:
        open_page(page, web_ui, "/memory")
        expect(page.get_by_text("The cat is called Miso", exact=True)).to_be_visible()
    page.context.close()
