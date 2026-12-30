"""The library, the graph of its skills, and changing a file in it."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from tests.e2e.web_ui.actions import button, expect_toast, open_page

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Page

    from tests.e2e.web_ui.served import ServedWebUi

FILE = "core_integrations.og"
TARGET = f"/authoring/targets/{FILE}"


def installed(web_ui: ServedWebUi) -> set[str]:
    return {skill["name"].replace("_", "-") for skill in web_ui.read("/skills")}


def test_a_skill_from_the_kennel_is_added_after_you_agree(
    page: Page, web_ui: ServedWebUi, browser_name: str
) -> None:
    # Each engine adds another one, because it stays added.
    available = [skill["name"] for skill in web_ui.read("/skills/kennel")]
    name = available[0 if browser_name == "webkit" else -1]
    assert name not in installed(web_ui)
    open_page(page, web_ui, "/skills")
    button(page, "Browse the kennel").first.click()
    kennel = page.get_by_role("dialog", name="Browse the kennel")
    card = kennel.locator("div").filter(has=page.get_by_text(name, exact=True))
    add = card.filter(has=page.get_by_role("button", name=re.compile("^Add"))).last
    consent = page.get_by_role("alertdialog", name=re.compile(name))

    add.get_by_role("button", name=re.compile("^Add")).click()
    button(consent, "Cancel").click()
    expect(consent).to_have_count(0)
    assert name not in installed(web_ui)

    if not kennel.is_visible():
        button(page, "Browse the kennel").first.click()
    add.get_by_role("button", name=re.compile("^Add")).click()
    button(consent, "Add and allow").click()

    expect_toast(page, f"Added {name}")
    assert name in installed(web_ui)


def test_the_kennel_closes(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/skills")
    kennel = page.get_by_role("dialog", name="Browse the kennel")
    for way in ("button", "Escape"):
        button(page, "Browse the kennel").first.click()
        expect(kennel).to_be_visible()
        if way == "button":
            button(kennel, "Close kennel browser").click()
        else:
            page.keyboard.press("Escape")
        expect(kennel).to_have_count(0)


def test_the_note_about_skills_stays_away_on_every_page(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/skills")
    button(page, "Dismiss explainer").click()

    for path in ("/skills", "/og", "/authoring"):
        open_page(page, web_ui, path)
        expect(page.get_by_role("heading", level=1)).to_be_visible()
        expect(button(page, "Dismiss explainer")).to_have_count(0)


def test_the_graph_and_the_tree_select_a_skill(page: Page, web_ui: ServedWebUi) -> None:
    node = next(n for n in web_ui.read("/og/graph")["nodes"] if n["name"] == "morning_briefing")
    open_page(page, web_ui, "/og")
    chosen = page.locator(f"g[data-id='{node['id']}']")

    chosen.focus()
    page.keyboard.press("Enter")
    expect(chosen).to_have_attribute("aria-pressed", "true")
    details = page.locator("#hachi-main")
    expect(details).to_contain_text("Three-pass read")
    expect(details).to_contain_text(f"Full{node['full']} tok")

    button(page, "Tree").click()
    expect(button(page, "Tree")).to_have_attribute("aria-pressed", "true")
    other = page.get_by_role("button", name=re.compile("travel_organizer")).first
    other.click()
    button(page, "Graph").click()
    selected = page.locator("g[data-id][aria-pressed=true]")
    expect(selected).to_have_attribute("aria-label", re.compile("^travel_organizer"))


@pytest.fixture
def source(web_ui: ServedWebUi) -> Iterator[str]:
    """Return the text of the file, and put it back after the test."""
    text = web_ui.read(TARGET)["source"]
    yield text
    with web_ui.api() as api:
        api.post(f"{TARGET}/source", json={"content": text}).raise_for_status()


def open_file(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/authoring")
    target = page.get_by_role("button", name=re.compile(f"^{re.escape(FILE)}"))
    target.click()
    button(page, "Source").click()
    expect(button(page, "Source")).to_have_attribute("aria-pressed", "true")


def test_an_edited_file_is_saved(page: Page, web_ui: ServedWebUi, source: str) -> None:
    open_file(page, web_ui)
    editor = page.get_by_role("textbox", name="Source editor")

    button(page, "Edit").click()
    editor.fill("something else")
    button(page, "Cancel").click()
    expect(editor).to_have_count(0)
    assert web_ui.read(TARGET)["source"] == source

    button(page, "Edit").click()
    expect(editor).to_have_value(source)
    editor.fill(f"# From the test\n{source}")
    button(page, "Save").click()

    expect(editor).to_have_count(0)
    expect(page.get_by_text("# From the test")).to_be_visible()
    assert web_ui.read(TARGET)["source"] == f"# From the test\n{source}"


def test_a_patch_is_rejected_applied_and_reverted(
    page: Page, web_ui: ServedWebUi, source: str
) -> None:
    web_ui.model.title = f"# From the model\n{source}"  # Its answer to anything but a chat.
    open_file(page, web_ui)
    wish = page.get_by_role("textbox", name="Describe the change you want")

    wish.fill("Add a comment")
    button(page, "Generate").click()
    expect(page.get_by_text("# From the model").first).to_be_visible()
    assert web_ui.read(TARGET)["source"] == source
    button(page, "Reject").click()
    expect(button(page, "Apply patch")).to_have_count(0)
    assert web_ui.read(TARGET)["source"] == source

    wish.fill("Add a comment")
    wish.press("Enter")
    button(page, "Apply patch").click()
    expect(button(page, "Revert")).to_be_visible()
    assert web_ui.read(TARGET)["source"].startswith("# From the model\n")

    button(page, "Revert").click()
    expect(button(page, "Revert")).to_have_count(0)
    assert web_ui.read(TARGET)["source"] == source
