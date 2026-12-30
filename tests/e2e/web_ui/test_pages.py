"""Every page of the web UI, in both engines."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from tests.e2e.web_ui.actions import button, open_page

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page

    from tests.e2e.web_ui.served import ServedWebUi

NAVIGATION = {
    "/": ("Home", "Welcome. Hachi is ready"),
    "/work": ("Work", "Work"),
    "/approvals": ("The leash", "The leash"),
    "/memory": ("Memory", "Memory"),
    "/skills": ("The library", "The library"),
    "/og": ("OG explorer", "OG explorer"),
    "/authoring": ("Authoring", "Authoring"),
    "/integrations": ("Integrations", "Integrations"),
    "/review": ("Review", "Review"),
    "/settings/general": ("Settings", "General"),
}
SIZES = {
    "wide": {"width": 1280, "height": 820},
    # The smallest window of the desktop app, and a phone.
    "smallest window": {"width": 480, "height": 560},
    "phone": {"width": 375, "height": 700},
}


def expect_heading(page: Page, name: str) -> None:
    expect(page.get_by_role("heading", name=name, level=1, exact=True)).to_be_visible()


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("path", NAVIGATION)
def test_a_page_opens_and_stays_after_a_reload(
    page: Page, web_ui: ServedWebUi, path: str, size: str
) -> None:
    page.set_viewport_size(SIZES[size])  # type: ignore[arg-type]
    open_page(page, web_ui, path)
    expect_heading(page, NAVIGATION[path][1])

    page.reload()

    expect_heading(page, NAVIGATION[path][1])
    assert page.url == f"{web_ui.url}{path}"
    # Nothing is wider than the window, so nothing is out of reach.
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("path", NAVIGATION)
def test_both_engines_show_the_same(
    browsers: dict[str, Browser], web_ui: ServedWebUi, path: str, size: str
) -> None:
    shown = {}
    for name, browser in browsers.items():
        context = browser.new_context(viewport=SIZES[size], locale="en-US")  # type: ignore[arg-type]
        context.route(re.compile(r"^https://"), lambda route: route.abort())
        tab = context.new_page()
        open_page(tab, web_ui, path)
        expect_heading(tab, NAVIGATION[path][1])
        tab.wait_for_load_state("networkidle")
        shown[name] = tab.locator("body").aria_snapshot()
        context.close()

    assert shown["webkit"] == shown["chromium"]


def test_the_sidebar_leads_to_every_page_without_a_reload(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui)
    page.evaluate("window.isSamePage = true")
    sidebar = page.get_by_role("navigation", name="Main")
    paths = ["/", *list(NAVIGATION)[1:]]

    for path in paths:
        link, heading = NAVIGATION[path]
        sidebar.get_by_role("link", name=link, exact=True).click()
        expect_heading(page, heading)
        expect(page).to_have_url(f"{web_ui.url}{path}")
        if link == "Settings":  # They have their own menu.
            break
        current = sidebar.locator("[aria-current=page]")
        expect(current).to_have_text(re.compile(link))

    page.get_by_role("link", name="Back to chat").click()
    expect_heading(page, "Welcome. Hachi is ready")
    page.go_back()
    expect_heading(page, "General")
    page.go_forward()
    expect_heading(page, "Welcome. Hachi is ready")
    assert page.evaluate("window.isSamePage")


def test_the_drawer_leads_to_a_page_on_a_phone(page: Page, web_ui: ServedWebUi) -> None:
    page.set_viewport_size(SIZES["phone"])  # type: ignore[arg-type]
    open_page(page, web_ui)
    drawer = page.get_by_role("complementary", name="Menu")

    button(page, "Open navigation").click()
    drawer.get_by_role("link", name="Memory", exact=True).click()

    expect_heading(page, "Memory")
    expect(drawer).to_be_hidden()
    button(page, "Open navigation").click()
    expect(drawer).to_be_visible()
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()


def test_the_skip_link_moves_the_focus_to_the_page(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/work")
    skip = page.get_by_role("link", name="Skip to content")

    skip.focus()
    page.keyboard.press("Enter")

    expect(page.locator("#hachi-main")).to_be_focused()


def test_an_unknown_address_says_so(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/nowhere")
    expect(page.get_by_text("Not Found")).to_be_visible()


def test_a_page_without_a_run_leads_back_to_the_chat(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/run")
    expect_heading(page, "No active run")

    button(page, "Open conversation").click()

    expect(page).to_have_url(f"{web_ui.url}/")
