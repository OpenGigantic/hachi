"""SettingsView: provider / memory / sub-agents / appearance / setup nav.

Faithful recreation of the Settings panel from the Hachi Cockpit design
(the Settings section of Hachi Cockpit.dc.html).  Left rail with five nav items;
content pane shows Provider & Model by default with live data from
``ConfigSnapshot`` and ``ModelInfo`` list.

Layout follows the same pattern as GovernanceView: Horizontal with two
Vertical containers (rail + content), each with a single Static inside.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from rich.text import Text
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from hachi.core.display import EMPTY_VALUE
from hachi.tui.cockpit.base import CockpitView
from hachi.tui.theme import (
    AMBER,
    BORDER_MUTED,
    BRAND,
    FOREGROUND,
    GREEN,
    MUTED,
    NAVY,
    SURFACE,
)

if TYPE_CHECKING:
    from textual.app import ComposeResult

    from hachi.tui.cockpit.data import CockpitData

_DIM = "#6E6A74"

# Left-rail section labels (sentence-case, calm)
_SECTIONS = [
    "Provider",
    "Memory",
    "Sub-agents",
    "Appearance",
    "Setup wizard",
]


class SettingsView(CockpitView):
    """Settings view with left-rail section nav.

    Left rail: Provider / Memory / Sub-agents / Appearance / Setup wizard.
    Content pane: selected section's fields.  Default = Provider.

    Navigation:
    - j/k (via ``move_selection``) moves the rail cursor.
    - The content pane refreshes on each selection change.

    Data sources: ``CockpitData.config()``, ``CockpitData.models()``,
    ``CockpitData.setup()``.
    """

    view_id: ClassVar[str] = "settings"

    DEFAULT_CSS = f"""
    SettingsView {{
        height: 1fr;
        width: 1fr;
        background: {SURFACE};
    }}
    #settings-rail {{
        width: 22;
        border-right: solid {BORDER_MUTED};
        padding: 1 1;
        height: 1fr;
    }}
    #settings-rail-label {{
        height: auto;
    }}
    #settings-content {{
        padding: 1 2;
        overflow-y: auto;
        height: 1fr;
    }}
    #settings-pane {{
        height: auto;
    }}
    """

    _selected: int = 0
    _data: CockpitData | None = None

    def compose(self) -> ComposeResult:
        """Build the two-panel layout."""
        with Horizontal():
            with Vertical(id="settings-rail"):
                yield Static("", id="settings-rail-label")
            with Vertical(id="settings-content"):
                yield Static("", id="settings-pane")

    def populate(self, data: CockpitData) -> None:
        """Load config/model data and render the default Provider section."""
        self._data = data
        self._refresh_panels()

    # ------------------------------------------------------------------
    # Hook: j/k navigation
    # ------------------------------------------------------------------

    def move_selection(self, delta: int) -> None:
        """Move the rail selection by *delta* (+1 down, -1 up) and refresh."""
        self._selected = (self._selected + delta) % len(_SECTIONS)
        self._refresh_panels()

    def switch_model(self) -> None:
        """Cycle to the next available model and persist via PUT /config/provider (key: m).

        Reads the model list from data.models(), finds the current model position,
        and advances to the next one.  Silently no-ops if offline or no data.
        """
        if self._data is None:
            return
        models = self._data.models()
        if not models:
            scr: Any = self.app.screen
            if hasattr(scr, "notify_toast"):
                scr.notify_toast("no models available", glyph="◈")
            return
        cfg = self._data.config()
        current = cfg.model if cfg else ""
        model_ids = [m.id for m in models]
        try:
            idx = model_ids.index(current)
            next_idx = (idx + 1) % len(model_ids)
        except ValueError:
            next_idx = 0
        next_model = model_ids[next_idx]
        saved = self._data.switch_model(next_model)
        # Re-populate so the displayed model reflects the change.
        self._refresh_panels()
        message = f"model → {next_model}" if saved else "model not changed"
        scr2: Any = self.app.screen
        if hasattr(scr2, "notify_toast"):
            scr2.notify_toast(message, glyph="⟳" if saved else "!")

    # ------------------------------------------------------------------
    # Internal rendering
    # ------------------------------------------------------------------

    def _refresh_panels(self) -> None:
        """Re-draw both panels for the current selection."""
        self.query_one("#settings-rail-label", Static).update(self._build_rail())
        self.query_one("#settings-pane", Static).update(self._build_content())

    def _build_rail(self) -> Text:
        """Build the rail Text with the selected item highlighted."""
        t = Text()
        for i, label in enumerate(_SECTIONS):
            if i == self._selected:
                t.append(f" {label}\n", style=f"bold {BRAND}")
            else:
                t.append(f" {label}\n", style=MUTED)
        return t

    def _build_content(self) -> Text:
        """Dispatch to the appropriate section builder."""
        section = _SECTIONS[self._selected]
        builders = {
            "Provider": self._section_provider,
            "Memory": self._section_memory,
            "Sub-agents": self._section_subagents,
            "Appearance": self._section_appearance,
            "Setup wizard": self._section_setup,
        }
        return builders[section]()

    # ------------------------------------------------------------------
    # Section builders
    # ------------------------------------------------------------------

    def _section_provider(self) -> Text:
        """Build the provider & model section from config() + models()."""
        cfg = self._data.config() if self._data else None
        model_list = self._data.models() if self._data else []

        provider = cfg.provider_kind if cfg else EMPTY_VALUE
        model = cfg.model if cfg else EMPTY_VALUE
        tier = cfg.tier if cfg else EMPTY_VALUE

        t = Text()
        t.append("Provider & model\n\n", style=FOREGROUND)

        t.append("provider  ", style=_DIM)
        t.append(f"{provider}\n", style=MUTED)

        t.append("model     ", style=_DIM)
        t.append(f"{model}  ", style=MUTED)
        t.append("[m] switch\n", style=NAVY)

        # List allowed models from API
        if model_list:
            labels = " · ".join(
                (m.label or m.id) + (" *" if m.recommended else "") for m in model_list[:6]
            )
            t.append("allowed   ", style=_DIM)
            t.append(f"{labels}\n", style=MUTED)
        else:
            t.append("allowed   ", style=_DIM)
            t.append(f"{EMPTY_VALUE}\n", style=MUTED)

        t.append("tier      ", style=_DIM)
        t.append(f"{tier}\n", style=MUTED)
        if cfg and cfg.tier_notice:
            t.append(f"{cfg.tier_notice}\n", style=AMBER)

        t.append("\n")
        t.append(
            "providers: anthropic · openai-compatible · openrouter · groq"
            " · together · deepseek · gemini · ollama\n"
            "To use another one, quit and run: hachi quickstart\n",
            style=_DIM,
        )
        return t

    def _section_memory(self) -> Text:
        """Build the memory section from ConfigSnapshot flags."""
        cfg = self._data.config() if self._data else None
        t = Text()
        t.append("Memory\n\n", style=FOREGROUND)
        for label, is_on in (
            ("session history   ", cfg.enable_session_history if cfg else None),
            ("semantic memory   ", cfg.enable_semantic_memory if cfg else None),
        ):
            t.append(label, style=_DIM)
            state = EMPTY_VALUE if is_on is None else "on" if is_on else "off"
            t.append(f"{state}\n", style=GREEN if is_on else MUTED)

        t.append("\n")
        t.append(
            "long-term memory: workspace facts · profile · directives · delegation log\n",
            style=_DIM,
        )
        t.append("compaction: deferred / async (never inline per turn)\n", style=_DIM)
        return t

    def _section_subagents(self) -> Text:
        """Build the sub-agents section with the model they use."""
        cfg = self._data.config() if self._data else None
        model = cfg.model if cfg else EMPTY_VALUE

        t = Text()
        t.append("Sub-agents\n\n", style=FOREGROUND)

        t.append("default model     ", style=_DIM)
        t.append(f"{model}\n", style=MUTED)

        t.append("\n")
        t.append(
            "Delegation creates a scoped ToolRegistry per role;\n"
            "results returned via delegation_log in memory.\n",
            style=_DIM,
        )
        return t

    @staticmethod
    def _section_appearance() -> Text:
        """Build the appearance section (static display)."""
        t = Text()
        t.append("Appearance\n\n", style=FOREGROUND)
        t.append("theme     ", style=_DIM)
        t.append("hachi (warm-dark)\n", style=MUTED)
        t.append("palette   ", style=_DIM)
        t.append(
            "brand #E25A44 · navy #7C9BD1 · amber #E0922E · green #3F9D6B\n",
            style=MUTED,
        )
        return t

    def _section_setup(self) -> Text:
        """Build the setup wizard section from SetupState."""
        state = self._data.setup() if self._data else None

        t = Text()
        t.append("Setup wizard\n\n", style=FOREGROUND)
        if state is None:
            t.append("not loaded\n", style=MUTED)
        elif state.needs_setup:
            t.append("Setup isn't finished.\n", style=BRAND)
            t.append("Quit, and run: hachi quickstart\n", style=MUTED)
        else:
            t.append("Setup complete  ✓\n", style=GREEN)
            t.append("To go through it again, quit and run: hachi quickstart\n", style=MUTED)
        return t
