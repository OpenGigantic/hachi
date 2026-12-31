"""A conversation: sending, streaming, stopping, retrying, editing, and what goes with it."""

from __future__ import annotations

import re
import threading
from typing import TYPE_CHECKING, Any

from playwright.sync_api import expect

from tests.e2e.web_ui.actions import (
    button,
    expect_toast,
    message_box,
    reply_with,
    send,
    start_chat,
    wait_for_reply,
    wait_until_stored,
)
from tests.e2e.web_ui.served import Answer

if TYPE_CHECKING:
    from playwright.sync_api import Page

    from tests.e2e.web_ui.served import ServedWebUi

# Keeps what the page copies away from the clipboard of the person who runs the tests.
KEEP_COPIES = """
window.copies = [];
Object.defineProperty(navigator, 'clipboard', {
  value: { writeText: async (text) => { window.copies.push(text); } },
});
"""


def test_enter_sends_and_shift_enter_starts_a_line(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    web_ui.answers[:] = [Answer("Two lines arrived.")]
    box = message_box(page)

    box.press_sequentially("one")
    box.press("Shift+Enter")
    box.press_sequentially("two")
    expect(box).to_have_value("one\ntwo")
    box.press("Enter")

    expect(reply_with(page, "Two lines arrived.")).to_be_visible()
    expect(box).to_have_value("")
    assert "one\\ntwo" in web_ui.model.last_chat["body"]


def test_a_reply_shows_up_while_it_is_written(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    end = threading.Event()
    text = (
        "This is **bold**, [a link](https://example.com/page).\n\n```python\nprint(1)\n```\n\nThen"
    )
    send(page, web_ui, "Hello", Answer(text, end=end))

    expect(page.locator("strong", has_text="bold")).to_be_visible()
    expect(page.locator("code", has_text="print(1)")).to_be_visible()
    expect(button(page, "Stop generating")).to_be_visible()
    # What you type meanwhile stays, and isn't sent.
    message_box(page).fill("Next question")
    message_box(page).press("Enter")
    expect(message_box(page)).to_have_value("Next question")

    end.set()
    wait_for_reply(page)
    link = page.get_by_role("link", name="a link")
    expect(link).to_have_attribute("href", "https://example.com/page")
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("rel", re.compile("noopener|noreferrer"))
    expect(message_box(page)).to_have_value("Next question")


def test_stop_ends_the_reply(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    end = threading.Event()
    send(page, web_ui, "Tell me a long story", Answer("Once upon a time", end=end))
    expect(reply_with(page, "Once upon a time")).to_be_visible()

    button(page, "Stop generating").click()

    expect_toast(page, "Stopped. Hachi is resting")
    wait_for_reply(page)
    end.set()


def test_a_failed_reply_can_be_tried_again(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    send(page, web_ui, "Hello", Answer(status=400))
    expect(reply_with(page, "The model is broken.")).to_be_visible()

    web_ui.answers[:] = [Answer("Now it works.")]
    button(page, "Retry").click()

    expect(reply_with(page, "Now it works.")).to_be_visible()
    expect(button(page, "Retry")).to_have_count(0)
    expect(reply_with(page, "The model is broken.")).to_have_count(0)


def test_an_edited_message_replaces_what_came_after_it(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    send(page, web_ui, "First question", Answer("First answer."))
    expect(reply_with(page, "First answer.")).to_be_visible()
    wait_for_reply(page)

    button(page, "Edit message").click()
    editor = page.get_by_role("form", name="Edit message")
    field = editor.get_by_role("textbox", name="Edited message")
    expect(button(editor, "Send")).to_be_disabled()
    field.press("Escape")
    expect(editor).to_have_count(0)

    button(page, "Edit message").click()
    field.fill("Better question")
    web_ui.answers[:] = [Answer("Better answer.")]
    button(editor, "Send").click()

    expect(reply_with(page, "Better answer.")).to_be_visible()
    expect(page.locator("#hachi-main p", has_text="First")).to_have_count(0)
    assert "First question" not in web_ui.model.last_chat["body"]


def test_copy_buttons_copy_the_text(page: Page, web_ui: ServedWebUi) -> None:
    page.add_init_script(KEEP_COPIES)
    start_chat(page, web_ui)
    send(page, web_ui, "My question", Answer("Run this.\n\n```sh\nls -la\n```"))
    wait_for_reply(page)

    button(page, "Copy code").click()
    expect(button(page, "Copied to clipboard")).to_be_visible()
    button(page, "Copy message").first.click()
    expect(page.get_by_role("button", name="Copied!")).to_be_visible()

    assert page.evaluate("window.copies.map((text) => text.trim())") == ["ls -la", "My question"]


def test_the_slash_menu_fills_in_a_command(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    box = message_box(page)
    menu = page.get_by_role("listbox", name="Slash commands")

    box.press_sequentially("/")
    expect(menu.get_by_role("option")).to_have_count(4)
    box.press("Escape")
    expect(menu).to_have_count(0)

    box.fill("")
    box.press_sequentially("/re")
    expect(menu.get_by_role("option")).to_have_text([re.compile("^/remember")])
    expect(box).to_have_attribute("aria-activedescendant", "slash-item-0")
    box.focus()
    box.press("Enter")
    expect(box).to_have_value("/remember ")
    box.press_sequentially("the bins go out on Monday")
    box.press("Enter")

    expect(reply_with(page, "Hachi will remember")).to_be_visible()
    facts = web_ui.api().get("/memory").text
    assert "the bins go out on Monday" in facts


def test_several_files_go_with_a_message(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    files = [
        {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"The first secret is blue."},
        {"name": "list.md", "mimeType": "text/markdown", "buffer": b"The second secret is red."},
        {"name": "extra.txt", "mimeType": "text/plain", "buffer": b"The third secret is green."},
    ]
    with page.expect_file_chooser() as chooser:
        button(page, "Attach a file").click()
    assert chooser.value.is_multiple()
    chooser.value.set_files(files)  # type: ignore[arg-type]
    for file in files:
        expect(button(page, f"Remove {file['name']}")).to_be_visible()
    expect(page.get_by_text("Uploading…")).to_have_count(0)

    button(page, "Remove extra.txt").click()
    expect(button(page, "Remove extra.txt")).to_have_count(0)
    send(page, web_ui, "What are the secrets?", Answer("Blue and red."))

    expect(reply_with(page, "Blue and red.")).to_be_visible()
    body = web_ui.model.last_chat["body"]
    assert "The first secret is blue." in body
    assert "The second secret is red." in body
    assert "The third secret is green." not in body


def test_an_attached_file_opens_in_a_window_of_its_own(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    file = {"name": "page.html", "mimeType": "text/html", "buffer": b"<h1>From the file</h1>"}
    page.locator("input[type=file]").set_input_files(file)  # type: ignore[arg-type]
    expect(page.get_by_text("Uploading…")).to_have_count(0)

    with page.context.expect_page() as opened:
        page.get_by_role("button", name=re.compile("^page.html")).click()

    assert opened.value.url.startswith("blob:")
    expect(opened.value.get_by_text("From the file")).to_be_visible()


def test_a_conversation_is_still_there_after_a_reload(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    send(page, web_ui, "Remember the reload", Answer("I am still here."))
    expect(reply_with(page, "I am still here.")).to_be_visible()
    wait_for_reply(page)

    page.reload()

    expect(reply_with(page, "Remember the reload")).to_be_visible()
    expect(reply_with(page, "I am still here.")).to_be_visible()
    send(page, web_ui, "And now?", Answer("It goes on."))
    expect(reply_with(page, "It goes on.")).to_be_visible()
    assert "Remember the reload" in web_ui.model.last_chat["body"]


def test_a_draft_survives_a_visit_to_another_page(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    message_box(page).fill("half a sentence")
    sidebar = page.get_by_role("navigation", name="Main")

    sidebar.get_by_role("link", name="Work", exact=True).click()
    sidebar.get_by_role("link", name="Home", exact=True).click()

    expect(message_box(page)).to_have_value("half a sentence")


def test_a_past_conversation_can_be_read_and_deleted(page: Page, web_ui: ServedWebUi) -> None:
    web_ui.model.title = f"Old talk {threading.get_native_id()}{id(page)}"
    start_chat(page, web_ui)
    send(page, web_ui, "Something old", Answer("An old answer."))
    picker = page.get_by_role("button", name=f"{web_ui.model.title}: switch conversation")
    expect(picker).to_be_visible()
    button(page, "New chat").click()
    expect(reply_with(page, "An old answer.")).to_have_count(0)

    page.get_by_role("button", name=re.compile("switch conversation$")).click()
    sessions = page.get_by_role("group", name="Recent sessions")
    sessions.get_by_role("button", name=re.compile(f"^{web_ui.model.title}")).click()
    expect(reply_with(page, "An old answer.")).to_be_visible()

    page.get_by_role("button", name=re.compile("switch conversation$")).click()
    button(sessions, f"Delete {web_ui.model.title}").click()
    dialog = page.get_by_role("dialog", name="Delete this conversation?")
    button(dialog, "Cancel").click()
    expect(dialog).to_have_count(0)
    if not sessions.is_visible():
        page.get_by_role("button", name=re.compile("switch conversation$")).click()
    button(sessions, f"Delete {web_ui.model.title}").click()
    button(dialog, "Delete").click()

    expect_toast(page, "Conversation deleted")
    assert web_ui.model.title not in web_ui.api().get("/sessions").text


def test_a_long_conversation_leads_back_to_its_end(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    send(page, web_ui, "Write a lot", Answer("\n\n".join(f"Line {n}." for n in range(80))))
    last = reply_with(page, "Line 79.")
    expect(last).to_be_in_viewport()

    reply_with(page, "Line 0.").first.scroll_into_view_if_needed()
    expect(last).not_to_be_in_viewport()
    button(page, "Jump to latest message").click()

    expect(last).to_be_in_viewport()


def test_the_voice_menu_offers_its_three_ways(page: Page, web_ui: ServedWebUi) -> None:
    """The menu is as far as a test can go without a microphone."""
    start_chat(page, web_ui)

    button(page, "Talk to Hachi").click()

    for name in ("Push to talk", "Dictate", "Continuous"):
        expect(page.get_by_role("menuitem", name=re.compile(name))).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("menuitem")).to_have_count(0)


def test_a_suggestion_starts_a_conversation(page: Page, web_ui: ServedWebUi) -> None:
    start_chat(page, web_ui)
    web_ui.answers[:] = [Answer("Let us begin.")]

    button(page, "Create a routine").click()

    expect(reply_with(page, "Let us begin.")).to_be_visible()


def test_a_file_that_was_not_uploaded_holds_the_message_back(
    page: Page, web_ui: ServedWebUi
) -> None:
    start_chat(page, web_ui)
    chats = len(web_ui.model.chats)
    page.route(re.compile("/api/files[^/]*$"), lambda route: route.abort())
    file = {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"The secret is blue."}
    page.locator("input[type=file]").set_input_files(file)  # type: ignore[arg-type]
    message_box(page).fill("What is this?")
    warning = page.get_by_text("Remove failed attachments before sending.")

    expect(warning).to_be_visible()
    expect(button(page, "Send message")).to_be_disabled()
    message_box(page).press("Enter")
    assert len(web_ui.model.chats) == chats
    button(page, "Remove notes.txt").click()

    expect(warning).to_have_count(0)
    send(page, web_ui, "Never mind", Answer("All right."))
    expect(reply_with(page, "All right.")).to_be_visible()


def test_the_menu_of_commands_works_with_the_mouse_and_opens_the_conversations(
    page: Page, web_ui: ServedWebUi
) -> None:
    start_chat(page, web_ui)
    box = message_box(page)
    menu = page.get_by_role("listbox", name="Slash commands")

    box.press_sequentially("/")
    menu.get_by_role("option").filter(has_text="/memory").click()
    expect(box).to_have_value("/memory ")
    box.fill("")
    box.press_sequentially("/")
    for _step in range(3):
        box.press("ArrowDown")
    box.press("Enter")

    expect(page.get_by_role("group", name="Recent sessions")).to_be_visible()
    expect(box).to_have_value("")


def test_deleting_a_conversation_can_forget_what_it_taught(page: Page, web_ui: ServedWebUi) -> None:
    web_ui.model.title = f"Taught {threading.get_native_id()}{id(page)}"
    start_chat(page, web_ui)
    # Only a fact that no other conversation taught can be forgotten along with this one.
    fact = f"The shelf number is {id(page)}."
    wait_until_stored(web_ui, "/jobs/active", [], lambda jobs: jobs)
    before = web_ui.model.facts
    web_ui.model.facts = {"nodes": [{"name": "shelf", "role": "fact", "dense": fact}]}
    send(page, web_ui, f"{fact} Please remember it.", Answer("Noted."))
    wait_for_reply(page)

    def knows_it(memory: dict[str, Any]) -> bool:
        return fact in [known["text"] for group in memory["groups"] for known in group["facts"]]

    wait_until_stored(web_ui, "/memory", True, knows_it)
    web_ui.model.facts = before
    page.get_by_role("button", name=f"{web_ui.model.title}: switch conversation").click()
    button(page, f"Delete {web_ui.model.title}").click()
    dialog = page.get_by_role("dialog", name="Delete this conversation?")
    button(dialog, "Show the fact").click()
    expect(dialog.get_by_text(fact)).to_be_visible()
    dialog.locator("label", has_text="Also forget this fact").click()
    button(dialog, "Delete").click()

    expect_toast(page, "Conversation deleted, and its facts forgotten")
    wait_until_stored(web_ui, "/memory", False, knows_it)
    assert web_ui.model.title not in web_ui.api().get("/sessions").text
