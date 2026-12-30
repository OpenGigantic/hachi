"""What Hachi asks before it acts, in the conversation and on the page of its own."""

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


@pytest.fixture(autouse=True)
def _leave_nothing_waiting(web_ui: ServedWebUi) -> Iterator[None]:
    yield
    with web_ui.api() as api:
        for request in web_ui.read("/approvals")["pending"]:
            api.post(f"/approvals/{request['request_id']}", json={"action": "deny"})


def ask_to_write(page: Page, web_ui: ServedWebUi, file: Path) -> Locator:
    """Let the model write outside of the allowed folders, and return the request."""
    call = {"name": "write_file", "input": {"path": str(file), "content": "from the model"}}
    send(page, web_ui, f"Write {file.name}", Answer(call=call), Answer("That is that."))
    request = page.locator("#hachi-main").get_by_role("group", name="filesystem")
    expect(request).to_contain_text(str(file))
    return request


def test_a_declined_action_does_not_happen(page: Page, web_ui: ServedWebUi, tmp_path: Path) -> None:
    file = tmp_path / "declined.txt"
    start_chat(page, web_ui)

    request = ask_to_write(page, web_ui, file)
    leash = page.get_by_role("navigation", name="Main").get_by_role(
        "link", name=re.compile("leash")
    )
    expect(leash).to_contain_text("1")
    button(request, "Decline").click()

    expect_toast(page, "Stayed put. Hachi is resting")
    expect(request).to_have_count(0)
    expect(button(page, "Send message")).to_be_visible()
    assert not file.exists()


def test_an_action_that_is_allowed_once_asks_again(
    page: Page, web_ui: ServedWebUi, tmp_path: Path
) -> None:
    file = tmp_path / "allowed.txt"
    start_chat(page, web_ui)

    button(ask_to_write(page, web_ui, file), "Allow once").click()
    expect(reply_with(page, "That is that.")).to_be_visible()
    assert file.read_text(encoding="utf-8") == "from the model"

    file.unlink()
    button(ask_to_write(page, web_ui, file), "Decline").click()
    expect(button(page, "Send message")).to_be_visible()
    assert not file.exists()


def test_the_leash_page_answers_a_request_from_the_chat(
    page: Page, web_ui: ServedWebUi, tmp_path: Path
) -> None:
    file = tmp_path / "from-the-page.txt"
    start_chat(page, web_ui)
    ask_to_write(page, web_ui, file)

    page.get_by_role("navigation", name="Main").get_by_role(
        "link", name=re.compile("leash")
    ).click()
    expect(page.get_by_text("1 thing")).to_be_visible()
    button(
        page.locator("#hachi-main").get_by_role("group", name="filesystem"), "Allow once"
    ).click()

    expect(page.get_by_text("Nothing pending")).to_be_visible()
    page.get_by_role("navigation", name="Main").get_by_role("link", name="Home").click()
    expect(reply_with(page, "That is that.").last).to_be_visible()
    assert file.exists()


def test_a_request_is_still_there_after_a_reload(
    page: Page, web_ui: ServedWebUi, tmp_path: Path
) -> None:
    file = tmp_path / "after-a-reload.txt"
    start_chat(page, web_ui)
    request = ask_to_write(page, web_ui, file)

    page.reload()

    button(request, "Allow once").click()
    expect(page.get_by_text("connected", exact=True)).to_be_visible()
    expect(request).to_have_count(0)
    expect(reply_with(page, "That is that.")).to_be_visible()
    assert file.exists()


def test_the_note_about_the_leash_stays_away_once_dismissed(
    page: Page, web_ui: ServedWebUi
) -> None:
    open_page(page, web_ui, "/approvals")
    dismiss = button(page, "Dismiss: What is the leash?")

    dismiss.click()
    expect(dismiss).to_have_count(0)

    page.reload()
    expect(page.get_by_text("Nothing pending")).to_be_visible()
    expect(dismiss).to_have_count(0)


def test_a_standing_permission_takes_two_clicks_and_ends_the_questions(
    page: Page, web_ui: ServedWebUi, tmp_path: Path
) -> None:
    file = tmp_path / "always.txt"
    start_chat(page, web_ui)
    request = ask_to_write(page, web_ui, file)

    request.get_by_role("button", name=re.compile("^Always allow")).click()
    assert len(web_ui.read("/approvals")["pending"]) == 1
    confirm(request)

    expect_toast(page, "Allowed. Hachi won't ask again for this in this session")
    expect(reply_with(page, "That is that.")).to_be_visible()
    assert file.exists()

    file.unlink()
    call = {"name": "write_file", "input": {"path": str(file), "content": "again"}}
    send(page, web_ui, "And again", Answer(call=call), Answer("Done without asking."))
    expect(reply_with(page, "Done without asking.")).to_be_visible()
    assert file.read_text(encoding="utf-8") == "again"


def test_all_waiting_requests_are_declined_at_once(
    page: Page, web_ui: ServedWebUi, tmp_path: Path
) -> None:
    files = [tmp_path / "one.txt", tmp_path / "two.txt"]
    for file in files:
        start_chat(page, web_ui)
        ask_to_write(page, web_ui, file)
    open_page(page, web_ui, "/approvals")
    assert len(web_ui.read("/approvals")["pending"]) == 2

    everything = page.get_by_role("button", name=re.compile("^Decline all"))
    everything.click()
    assert len(web_ui.read("/approvals")["pending"]) == 2
    confirm(page)

    expect(page.get_by_text("Nothing pending")).to_be_visible()
    wait_until_stored(web_ui, "/approvals", [], lambda stored: stored["pending"])
    assert not any(file.exists() for file in files)
