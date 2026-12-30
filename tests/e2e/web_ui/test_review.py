"""Rating what Hachi said, and leaving a note."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from playwright.sync_api import expect

from tests.e2e.web_ui.actions import (
    button,
    expect_toast,
    reply_with,
    send,
    start_chat,
    wait_until_stored,
)
from tests.e2e.web_ui.served import Answer

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

    from tests.e2e.web_ui.served import ServedWebUi


def open_turn(page: Page, web_ui: ServedWebUi) -> tuple[str, Locator]:
    """Have a conversation, and return its question and its card on the review page."""
    question = f"Question {uuid.uuid4().hex[:6]}"
    start_chat(page, web_ui)
    send(page, web_ui, question, Answer("An answer to rate."))
    expect(reply_with(page, "An answer to rate.")).to_be_visible()
    page.get_by_role("navigation", name="Main").get_by_role("link", name="Review").click()
    cards = page.locator("#hachi-main div").filter(has=page.get_by_text(question))
    return question, cards.filter(has=page.get_by_role("button", name="Thumbs up")).last


def pick(question: str, field: str) -> Any:
    def _read(stored: dict[str, Any]) -> Any:
        return next(t[field] for t in stored["interactions"] if t["user_input"] == question)

    return _read


def test_a_rating_can_be_changed(page: Page, web_ui: ServedWebUi) -> None:
    question, card = open_turn(page, web_ui)

    for name, rating in (("Thumbs up", "up"), ("Thumbs down", "down")):
        button(card, name).click()
        expect_toast(page, "Rating saved")
        expect(button(card, name)).to_have_attribute("aria-pressed", "true")
        wait_until_stored(web_ui, "/interactions", rating, pick(question, "rating"))

    page.reload()
    expect(button(card, "Thumbs down")).to_have_attribute("aria-pressed", "true")


def test_a_note_is_stored_and_can_be_edited(page: Page, web_ui: ServedWebUi) -> None:
    question, card = open_turn(page, web_ui)
    button(card, "Thumbs down").click()
    wait_until_stored(web_ui, "/interactions", "down", pick(question, "rating"))

    for opener, note in (("Add note", "Too short"), ("Edit note", "Too short, but true")):
        button(card, opener).click()
        card.get_by_role("textbox", name="Add a note about this turn").fill(note)
        button(card, "Save").click()
        expect(card.get_by_text(note, exact=True)).to_be_visible()
        wait_until_stored(web_ui, "/interactions", note, pick(question, "notes"))

    assert pick(question, "rating")(web_ui.read("/interactions")) == "down"
