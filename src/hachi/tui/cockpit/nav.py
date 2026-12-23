"""Navigation registry for the Hachi Cockpit.

Pure data module with no Textual imports. Fully unit-testable.
Defines the 12 views, their g-mnemonics, footer key hints, and command palette items.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ViewMeta:
    """Metadata for a single cockpit view."""

    view_id: str
    """Stable identifier used throughout the codebase."""
    label: str
    """Human-readable display name."""
    mnemonic: str
    """Single character after 'g' that navigates to this view (e.g. 'c' for 'gc')."""
    altitude: Literal["focus", "cockpit"]
    """'focus' for chat (operator focus mode), 'cockpit' for all data views."""


@dataclass(frozen=True)
class FooterKey:
    """A single key-hint pair shown in the footer."""

    key: str
    label: str


@dataclass(frozen=True)
class PaletteItem:
    """A single entry in the command palette."""

    section: Literal["go to", "do", "open"]
    label: str
    key: str
    """Keyboard shortcut hint (may be empty string)."""
    action: str
    """Action token the screen can dispatch. For 'go to' views this is 'go:<view_id>'."""


# ---------------------------------------------------------------------------
# The canonical ordered list of 12 views.
# Order and mnemonics EXACTLY match the help keymap in the design (Hachi Cockpit.dc.html).
# ---------------------------------------------------------------------------
VIEWS: tuple[ViewMeta, ...] = (
    ViewMeta(view_id="chat", label="chat", mnemonic="c", altitude="focus"),
    ViewMeta(view_id="dashboard", label="dashboard", mnemonic="d", altitude="cockpit"),
    ViewMeta(view_id="agents", label="agents", mnemonic="a", altitude="cockpit"),
    ViewMeta(view_id="tasks", label="tasks", mnemonic="t", altitude="cockpit"),
    ViewMeta(view_id="approvals", label="approvals", mnemonic="p", altitude="cockpit"),
    ViewMeta(view_id="governance", label="governance", mnemonic="g", altitude="cockpit"),
    ViewMeta(view_id="memory", label="memory", mnemonic="m", altitude="cockpit"),
    ViewMeta(view_id="skills", label="skills", mnemonic="k", altitude="cockpit"),
    ViewMeta(view_id="audit", label="audit", mnemonic="l", altitude="cockpit"),
    ViewMeta(view_id="resources", label="resources", mnemonic="r", altitude="cockpit"),
    ViewMeta(view_id="connections", label="connections", mnemonic="n", altitude="cockpit"),
    ViewMeta(view_id="settings", label="settings", mnemonic="s", altitude="cockpit"),
)

# Lookup maps derived from VIEWS, built once at import time.
_BY_ID: dict[str, ViewMeta] = {v.view_id: v for v in VIEWS}
_BY_MNEMONIC: dict[str, ViewMeta] = {v.mnemonic: v for v in VIEWS}


def view_by_id(view_id: str) -> ViewMeta | None:
    """Return the ViewMeta for *view_id*, or None if not found."""
    return _BY_ID.get(view_id)


def view_by_mnemonic(char: str) -> ViewMeta | None:
    """Return the ViewMeta whose g-mnemonic matches *char*, or None."""
    return _BY_MNEMONIC.get(char)


# ---------------------------------------------------------------------------
# Footer key hints: only keys that have a handler in the screen or the view.
# ---------------------------------------------------------------------------
_MOVE = FooterKey("↑↓", "move")
_SECTION = FooterKey("↑↓", "section")
_DETAILS = FooterKey("↵", "details")
_FILTER = FooterKey("/", "filter")

_FOOTER_KEYS: dict[str, list[FooterKey]] = {
    "chat": [
        FooterKey("↵", "send"),
        FooterKey("⌃J", "new line"),
        FooterKey("esc", "stop"),
        FooterKey("⌃O", "cockpit"),
    ],
    "dashboard": [
        FooterKey("p", "approvals"),
        FooterKey("t", "tasks"),
        FooterKey("l", "audit"),
    ],
    "agents": [_MOVE, _DETAILS, _FILTER],
    "tasks": [_MOVE, FooterKey("←→", "tab"), _DETAILS, _FILTER],
    "approvals": [
        FooterKey("y", "allow"),
        FooterKey("A", "always"),
        FooterKey("n", "deny"),
        _DETAILS,
    ],
    "governance": [
        _SECTION,
        FooterKey("T", "tier"),
        FooterKey("a", "apply"),
        FooterKey("v", "revert"),
    ],
    "memory": [
        FooterKey("1-6", "layer"),
        FooterKey("/", "search"),
        FooterKey("a", "add"),
        FooterKey("x", "delete"),
    ],
    "skills": [_MOVE, _DETAILS, _FILTER],
    "audit": [_MOVE, _DETAILS, _FILTER],
    "resources": [FooterKey("⌃R", "refresh")],
    "connections": [_MOVE, FooterKey("e", "on or off"), _FILTER],
    "settings": [_SECTION, FooterKey("m", "switch model")],
}


def common_keys(view_id: str) -> list[FooterKey]:
    """Return the hints for the keys that work in every view.

    A question mark is ordinary text in the chat, so the help key is left out there.
    """
    commands, leave = FooterKey("⌃K", "commands"), FooterKey("⌃Q", "quit")
    if view_id == "chat":
        return [commands, leave]
    return [FooterKey("⌃O", "chat"), commands, FooterKey("?", "help"), leave]


def footer_keys(view_id: str) -> list[FooterKey]:
    """Return the ordered footer key-hints for *view_id*.

    Returns an empty list for unknown view_ids.
    """
    return _FOOTER_KEYS.get(view_id, [])


# ---------------------------------------------------------------------------
# Command palette items. CommandPalette runs each action.
# ---------------------------------------------------------------------------
_DO = (
    ("approve all pending", "", "do:approve_all"),
    ("stop the running task", "", "do:stop_task"),
    ("switch model, in settings", "", "do:switch_model"),
    ("change the tier, in governance", "", "do:change_tier"),
    ("add a fact about you to memory", "", "do:add_fact"),
    ("quit", "⌃Q", "do:quit"),
)
_OPEN = (
    ("the approval that waits", "", "open:approval"),
    ("memory: facts about you", "", "open:memory_user"),
    ("memory: blocked writes", "", "open:memory_blocked"),
    ("keyboard shortcuts", "?", "open:help"),
)


def palette_items() -> list[PaletteItem]:
    """Return the full command palette item list.

    Items are grouped by section in order: 'go to', 'do', 'open'.
    The palette filters this list by what the person types.
    """
    views = [(view.label, f"g{view.mnemonic}", f"go:{view.view_id}") for view in VIEWS]
    return [
        *(PaletteItem("go to", *item) for item in views),
        *(PaletteItem("do", *item) for item in _DO),
        *(PaletteItem("open", *item) for item in _OPEN),
    ]
