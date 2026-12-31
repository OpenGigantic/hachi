"""What the tests do in the web UI again and again."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from playwright.sync_api import expect

from tests.e2e.web_ui.served import Answer, ServedWebUi

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

_STORE_SECONDS = 10
_POLL_SECONDS = 0.05
_ARMED = re.compile("Press again to confirm$")


def open_page(page: Page, web_ui: ServedWebUi, path: str = "/") -> None:
    """Open a page signed in, and wait until it has reached the gateway."""
    if path.startswith("/settings"):
        # The settings don't show the connection, but they load the config.
        with page.expect_response(lambda answer: answer.url.endswith("/api/config") and answer.ok):
            page.goto(web_ui.address(path))
        expect(page.get_by_role("navigation", name="Settings sections")).to_be_visible()
        return
    page.goto(web_ui.address(path))
    expect(page.get_by_text("connected", exact=True)).to_be_visible()


def message_box(page: Page) -> Locator:
    return page.get_by_role("textbox", name="Message Hachi")


def button(page: Page | Locator, name: str) -> Locator:
    return page.get_by_role("button", name=name, exact=True)


def start_chat(page: Page, web_ui: ServedWebUi) -> None:
    """Open the chat with a new conversation."""
    open_page(page, web_ui)
    button(page, "New chat").click()
    expect(message_box(page)).to_be_visible()


def send(page: Page, web_ui: ServedWebUi, text: str, *answers: Answer) -> None:
    """Send a message that the model answers with *answers*, one for each call to it."""
    web_ui.answers[:] = answers or [Answer()]
    message_box(page).fill(text)
    button(page, "Send message").click()


def wait_for_reply(page: Page) -> None:
    """Wait until Hachi has finished its reply."""
    expect(button(page, "Send message")).to_be_visible()
    expect(button(page, "Stop generating")).to_have_count(0)


def confirm(area: Page | Locator) -> None:
    """Press the armed button in *area* again. It ignores a press that comes too fast."""
    armed = area.get_by_role("button", name=_ARMED).first
    expect(armed).to_be_visible()
    while armed.count():
        armed.click()


def reply_with(page: Page, text: str) -> Locator:
    """Return the reply with this text, and not the copy of it that is only read aloud."""
    return page.locator("#hachi-main p").filter(has_text=text)


def expect_toast(page: Page, text: str) -> None:
    expect(page.get_by_role("status").filter(has_text=text).last).to_be_visible()


def wait_until_stored(
    web_ui: ServedWebUi, path: str, expected: object, pick: Callable[[Any], object]
) -> None:
    """Wait until what *pick* takes from the gateway's answer for *path* is *expected*."""
    deadline = time.monotonic() + _STORE_SECONDS
    while (stored := pick(web_ui.read(path))) != expected:
        assert time.monotonic() < deadline, f"{path} has {stored!r} instead of {expected!r}"
        time.sleep(_POLL_SECONDS)
