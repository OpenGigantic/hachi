"""The preview of Jarvis, which can't be installed yet."""

from __future__ import annotations

from typing import TYPE_CHECKING

from playwright.sync_api import expect

from tests.e2e.web_ui.actions import button, open_page

if TYPE_CHECKING:
    from playwright.sync_api import Page

    from tests.e2e.web_ui.served import ServedWebUi


def test_summon_jarvis_shows_a_preview_and_asks_nothing_of_the_mac(
    page: Page, web_ui: ServedWebUi
) -> None:
    asked: list[str] = []
    page.on("request", lambda request: asked.append(request.url))
    page.add_init_script("Object.defineProperty(navigator, 'platform', { get: () => 'MacIntel' })")
    open_page(page, web_ui, "/")

    button(page, "Summon Jarvis, coming soon").click()

    preview = page.get_by_role("dialog", name="Jarvis is coming soon")
    expect(preview.get_by_text("Sees your screen")).to_be_visible()
    button(preview, "Got it").click()
    expect(preview).to_have_count(0)
    assert not [url for url in asked if "/jarvis" in url]
