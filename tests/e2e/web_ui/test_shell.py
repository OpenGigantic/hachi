"""Signing in, the command palette, the theme, and losing the gateway."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from playwright.sync_api import expect

from tests.e2e.web_ui.actions import button, message_box, open_page, reply_with
from tests.e2e.web_ui.served import REPO, TOKEN, Answer, free_port, serve

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page

    from tests.e2e.web_ui.served import ServedWebUi

LIGHT, DARK = "rgb(251, 247, 239)", "rgb(22, 21, 26)"


def background(page: Page) -> str:
    """Return the color of the canvas that the page draws on."""
    script = """() => {
        const probe = document.createElement('div');
        probe.style.background = 'var(--hachi-canvas)';
        document.querySelector('#hachi-main').append(probe);
        const color = getComputedStyle(probe).backgroundColor;
        probe.remove();
        return color;
    }"""
    return str(page.evaluate(script))


def test_a_token_in_the_address_signs_in_and_leaves_the_address(
    page: Page, web_ui: ServedWebUi
) -> None:
    open_page(page, web_ui, "/work")

    assert page.url == f"{web_ui.url}/work"
    page.reload()
    expect(page.get_by_text("connected", exact=True)).to_be_visible()


def test_a_page_without_a_token_asks_for_it(page: Page, web_ui: ServedWebUi) -> None:
    page.goto(f"{web_ui.url}/work")
    heading = page.get_by_role("heading", name="Sign in to the gateway")
    field = page.get_by_label("Gateway token")
    expect(heading).to_be_visible()
    expect(button(page, "Sign in")).to_be_disabled()

    field.fill("a-wrong-token")
    button(page, "Sign in").click()
    expect(field).to_have_value("")
    expect(heading).to_be_visible()

    field.fill(TOKEN)
    field.press("Enter")
    expect(page.get_by_role("heading", name="Work", level=1)).to_be_visible()


def test_the_palette_opens_with_the_keyboard_and_goes_to_a_page(
    page: Page, web_ui: ServedWebUi
) -> None:
    open_page(page, web_ui)
    palette = page.get_by_role("dialog", name="Command palette")
    field = page.get_by_role("combobox", name="Search commands")
    shortcut = "Meta+k" if sys.platform == "darwin" else "Control+k"

    page.keyboard.press(shortcut)
    expect(field).to_be_focused()
    page.keyboard.press("Escape")
    expect(palette).to_be_hidden()

    page.keyboard.press(shortcut)
    field.fill("memory")
    expect(palette.get_by_role("option").first).to_contain_text("Go to Memory")
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", name="Memory", level=1)).to_be_visible()

    # It remembers what you used last, also after a reload.
    page.reload()
    button(page, "Search or jump… ⌘K").or_(button(page, "Search or jump… Ctrl K")).click()
    expect(palette.get_by_text("Recent", exact=True)).to_be_visible()
    field.fill("no such command")
    expect(palette.get_by_text("No matches. Try another search.")).to_be_visible()
    button(palette, "Clear search").click()
    expect(field).to_have_value("")
    button(palette, "Close command palette").click()
    expect(palette).to_be_hidden()


def test_the_arrow_keys_move_through_the_palette(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui)
    page.keyboard.press("ControlOrMeta+k")
    options = page.get_by_role("dialog", name="Command palette").get_by_role("option")
    first = options.first
    expect(first).to_have_attribute("aria-selected", "true")

    page.keyboard.press("ArrowDown")
    expect(options.nth(1)).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")
    expect(options.last).to_have_attribute("aria-selected", "true")


def choose_theme(page: Page, name: str) -> None:
    """Pick a theme in the settings by clicking its label, as you do."""
    group = page.get_by_role("group", name="Theme")
    group.locator("label", has_text=name).click()
    expect(group.get_by_role("radio", name=name)).to_be_checked()


def test_the_web_ui_is_dark_until_you_choose(page: Page, web_ui: ServedWebUi) -> None:
    page.emulate_media(color_scheme="light")
    open_page(page, web_ui, "/settings")
    dark = page.get_by_role("group", name="Theme").get_by_role("radio", name="Dark")
    expect(dark).to_be_checked()
    assert background(page) == DARK

    choose_theme(page, "Light")
    assert background(page) == LIGHT

    page.reload()
    light = page.get_by_role("group", name="Theme").get_by_role("radio", name="Light")
    expect(light).to_be_checked()
    assert background(page) == LIGHT


def test_light_stays_light_when_the_system_is_dark(page: Page, web_ui: ServedWebUi) -> None:
    page.emulate_media(color_scheme="dark")
    open_page(page, web_ui, "/settings")

    choose_theme(page, "Light")

    assert background(page) == LIGHT


def test_same_as_system_follows_the_system(page: Page, web_ui: ServedWebUi) -> None:
    page.emulate_media(color_scheme="light")
    open_page(page, web_ui, "/settings")
    choose_theme(page, "Same as system")
    assert background(page) == LIGHT

    page.emulate_media(color_scheme="dark")
    assert background(page) == DARK

    page.reload()
    system = page.get_by_role("group", name="Theme").get_by_role("radio", name="Same as system")
    expect(system).to_be_checked()
    assert background(page) == DARK


def test_the_first_visit_offers_a_tour(browser: Browser, tmp_path: Path) -> None:
    page = browser.new_context().new_page()
    with serve(tmp_path) as web_ui:
        open_page(page, web_ui)
        web_ui.answers[:] = [Answer("Welcome to the tour.")]

        button(page, "Take a quick tour").click()

        expect(reply_with(page, "Welcome to the tour.")).to_be_visible()
    page.context.close()


def test_the_operator_view_stays_on_after_a_reload(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/work")
    switch = page.get_by_role("switch", name="Operator view")
    tab = page.get_by_role("tab", name="Activity")
    expect(tab).to_have_count(0)

    switch.click(force=True)
    expect(tab).to_be_visible()

    page.reload()
    expect(switch).to_be_checked()
    expect(tab).to_be_visible()


def test_the_page_heals_when_the_gateway_comes_back(browser: Browser, tmp_path: Path) -> None:
    port = free_port()
    page = browser.new_context().new_page()
    with serve(tmp_path, port) as web_ui:
        open_page(page, web_ui)
        message_box(page).fill("half a sentence")
    banner = page.get_by_text("Reconnecting to Hachi on your machine…")
    expect(banner).to_be_visible(timeout=30_000)

    with serve(tmp_path, port):
        expect(banner).to_be_hidden(timeout=30_000)
        expect(page.get_by_text("connected", exact=True)).to_be_visible()
        # The page was not loaded again, so what you typed is still there.
        expect(message_box(page)).to_have_value("half a sentence")
    page.context.close()


def rename_assets(build: Path) -> None:
    """Give every script and stylesheet another name, as a build of a new version does."""
    assets = list((build / "assets").iterdir())
    names_assets = [path for path in assets if path.suffix in {".css", ".js"}]
    for path in [build / "index.html", *names_assets]:
        text = path.read_text("utf-8")
        for asset in assets:
            text = text.replace(asset.name, f"new-{asset.name}")
        path.write_text(text, "utf-8")
    for asset in assets:
        asset.rename(asset.with_name(f"new-{asset.name}"))


def test_an_update_reaches_open_and_new_pages(browser: Browser, tmp_path: Path) -> None:
    """BB-1482: a browser kept index.html, which names scripts that the update removed."""
    build = tmp_path / "build"
    shutil.copytree(REPO / "frontend/dist", build)
    # The older a document is, the longer a browser keeps it without asking.
    os.utime(build / "index.html", (0, 0))
    context = browser.new_context()
    open_tab = context.new_page()
    with serve(tmp_path, build=build) as web_ui:
        open_page(open_tab, web_ui)
        rename_assets(build)

        new_tab = context.new_page()
        open_page(new_tab, web_ui)
        assert "/assets/new-index-" in new_tab.content()

        open_tab.get_by_role("link", name="Memory", exact=True).click()
        expect(open_tab.get_by_role("heading", name="Memory", exact=True)).to_be_visible()
        assert "/assets/new-index-" in open_tab.content()
    context.close()
