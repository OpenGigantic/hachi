"""Every section of the settings, and what the gateway stores for each change."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from tests.e2e.web_ui.actions import button, expect_toast, open_page, wait_until_stored

if TYPE_CHECKING:
    from playwright.sync_api import Page

    from tests.e2e.web_ui.served import ServedWebUi

LEVELS = {"Guarded": "sandbox", "Open": "unrestricted", "Standard": "guided"}
RULES = {
    "Before spending over the per-task cap on one task": "spend_over_threshold",
    "Before sending anything outside your machine": "network_egress",
    "Before deleting files": "delete_files",
}


def open_section(page: Page, web_ui: ServedWebUi, name: str) -> None:
    open_page(page, web_ui, "/settings")
    sections = page.get_by_role("navigation", name="Settings sections")
    button(sections, name).click()
    expect(page.get_by_role("heading", name=name, level=2, exact=True)).to_be_visible()


def flip(page: Page, name: str) -> None:
    """Press a switch where a person does: its input is hidden behind the drawing."""
    page.get_by_role("switch", name=name).evaluate("(input) => input.click()")


def test_a_section_stays_open_after_a_reload(page: Page, web_ui: ServedWebUi) -> None:
    open_section(page, web_ui, "Spend")
    assert page.url.endswith("/settings#spend")

    page.reload()

    expect(page.get_by_role("heading", name="Spend", level=2, exact=True)).to_be_visible()


def test_the_setup_tier_is_stored(page: Page, web_ui: ServedWebUi) -> None:
    open_section(page, web_ui, "General")
    tiers = page.get_by_role("radiogroup", name="Setup tier")

    tiers.get_by_role("radio", name=re.compile("^Enhanced")).click()

    expect_toast(page, "Setup tier updated")
    page.reload()
    expect(tiers.get_by_role("radio", name=re.compile("^Enhanced"))).to_be_checked()

    # The arrow keys only move, and Enter chooses.
    tiers.get_by_role("radio", name=re.compile("^Enhanced")).press("ArrowDown")
    expect(tiers.get_by_role("radio", name=re.compile("^Enhanced"))).to_be_checked()
    page.keyboard.press("Enter")
    expect(tiers.get_by_role("radio", name=re.compile("^Power"))).to_be_checked()


def test_the_safety_level_is_stored(page: Page, web_ui: ServedWebUi) -> None:
    open_section(page, web_ui, "Permissions")
    levels = page.get_by_role("radiogroup", name="Safety level")
    for name, stored in LEVELS.items():
        choice = levels.get_by_role("radio", name=re.compile(f"^{name}"))
        choice.click()
        expect(choice).to_be_checked()
        wait_until_stored(web_ui, "/config", stored, lambda config: config["permissions"]["tier"])


@pytest.mark.parametrize("name", RULES)
def test_a_rule_to_ask_first_is_stored(page: Page, web_ui: ServedWebUi, name: str) -> None:
    open_section(page, web_ui, "Permissions")
    switch = page.get_by_role("switch", name=name)
    expect(switch).to_be_checked()

    for is_on in (False, True):
        flip(page, name)
        expect(switch).to_be_checked(checked=is_on)
        wait_until_stored(
            web_ui,
            "/config",
            is_on,
            lambda config: config["permissions"]["ask_before"][RULES[name]],
        )


def test_a_folder_and_a_command_can_be_allowed_and_removed(page: Page, web_ui: ServedWebUi) -> None:
    folder = web_ui.home / "Projects"
    folder.mkdir(exist_ok=True)
    open_section(page, web_ui, "Permissions")
    # The sidebar has this switch too.
    page.get_by_role("switch", name="Operator view").first.evaluate("(input) => input.click()")
    cases = (
        ("folder", "~/path/to/folder", str(folder), "folders"),
        ("command", "command name", "cargo", "commands"),
    )
    for label, placeholder, value, stored in cases:
        button(page, label).click()
        field = page.get_by_placeholder(placeholder)
        field.fill(value)
        field.press("Enter")
        remove = page.get_by_role(
            "button", name=re.compile(f"^Remove .*{value.rpartition('/')[2]}$")
        )
        expect(remove).to_be_visible()
        granted = web_ui.read("/config")["permissions"]["granted"][stored]
        assert any(entry.endswith(value) for entry in granted)

        remove.click()
        expect(remove).to_have_count(0)
        granted = web_ui.read("/config")["permissions"]["granted"][stored]
        assert not any(entry.endswith(value) for entry in granted)


@pytest.mark.parametrize(
    ("label", "stored"), [("Per-task cap", "per_task_cap_usd"), ("Daily cap", "daily_cap_usd")]
)
def test_a_spending_cap_is_stored_and_removed(
    page: Page, web_ui: ServedWebUi, label: str, stored: str
) -> None:
    open_section(page, web_ui, "Spend")
    field = page.get_by_role("spinbutton", name=label)

    button(page, f"{label} No cap").click()
    field.fill("0")
    field.press("Enter")
    expect(page.get_by_role("alert")).to_have_text("Enter a number greater than $0")
    field.fill("2.5")
    field.press("Enter")

    expect_toast(page, "Spend limits saved")
    expect(page.get_by_role("button", name=re.compile(f"^{label} \\$2.50?$"))).to_be_visible()
    wait_until_stored(web_ui, "/config", 2.5, lambda config: config["limits"][stored])

    button(page, f"Remove {label.lower()}").click()
    expect(button(page, f"{label} No cap")).to_be_visible()
    wait_until_stored(web_ui, "/config", None, lambda config: config["limits"][stored])


def test_a_provider_can_be_added_tested_edited_and_removed(page: Page, web_ui: ServedWebUi) -> None:
    open_section(page, web_ui, "AI & models")
    name = "my-server"

    button(page, "Add provider").click()
    dialog = page.get_by_role("dialog", name="Add a provider")
    dialog.get_by_role("button", name="OpenAI / compatible").click()
    dialog.get_by_label("Name", exact=True).fill(name)
    dialog.get_by_label("Base URL").fill(f"{web_ui.model.url}/v1")
    key = dialog.get_by_label("API key", exact=True)
    key.fill("a-test-key")
    expect(key).to_have_attribute("type", "password")
    button(dialog, "Show API key").click()
    expect(key).to_have_attribute("type", "text")
    button(dialog, "Test connection").click()
    expect(button(dialog, "Testing…")).to_have_count(0)
    # The gateway sends a key only to addresses outside of this computer.
    expect(dialog.get_by_text(re.compile("private or loopback address"))).to_be_visible()
    dialog.get_by_label("Default model (optional)").fill("a-model")
    button(dialog, "Add provider").click()

    expect(dialog).to_have_count(0)
    stored = web_ui.read("/config")["providers"][name]
    assert (stored["model"], stored["base_url"]) == ("a-model", f"{web_ui.model.url}/v1")
    assert "a-test-key" not in str(web_ui.read("/config"))

    button(page, "Edit").last.click()
    editor = page.get_by_role("dialog", name=f"Edit {name}")
    editor.get_by_label("Default model (optional)").fill("another-model")
    button(editor, "Save changes").click()
    expect(editor).to_have_count(0)
    assert web_ui.read("/config")["providers"][name]["model"] == "another-model"

    page.get_by_role("button", name=f"Remove {name}").click()
    assert name in web_ui.read("/config")["providers"]
    page.get_by_role("button", name=f"Confirm remove {name}").click()
    wait_until_stored(web_ui, "/config", False, lambda config: name in config["providers"])


def test_a_model_for_one_task_is_stored(page: Page, web_ui: ServedWebUi) -> None:
    def models_of_tasks() -> dict[str, list[str]]:
        rows = web_ui.read("/config/routing")["capabilities"]
        return {row["name"]: row["models"] for row in rows}

    before = models_of_tasks()
    open_section(page, web_ui, "AI & models")
    task = page.get_by_role("combobox", name="Conversation titles")
    expect(task).not_to_have_value("")

    task.select_option(label="Use default")
    button(page, "Save routing").click()

    expect(page.get_by_text("Routing saved")).to_be_visible()
    assert models_of_tasks() == {**before, "title_generation": []}
    page.reload()
    expect(task).to_have_value("")
    with web_ui.api() as api:
        body = {"default_model": "", "capabilities": before}
        api.put("/config/routing", json=body).raise_for_status()


def test_the_voice_form_is_stored(page: Page, web_ui: ServedWebUi) -> None:
    open_section(page, web_ui, "Voice")

    page.get_by_role("button", name=re.compile("^Advanced")).click()
    page.get_by_label("STT API key env var").fill("MY_VOICE_KEY")
    page.get_by_label("STT model").fill("whisper-large")
    page.get_by_label("TTS model").fill("tts-hd")
    button(page, "Save voice settings").click()

    expect(page.get_by_text("Saved", exact=True)).to_be_visible()
    stored = web_ui.read("/voice/config")
    assert stored["stt_api_key_env"] == "MY_VOICE_KEY"
    assert stored["stt_model"] == "whisper-large"
    assert stored["tts_model"] == "tts-hd"
    page.reload()
    page.get_by_role("button", name=re.compile("^Advanced")).click()
    expect(page.get_by_label("STT model")).to_have_value("whisper-large")
