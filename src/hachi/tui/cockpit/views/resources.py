"""ResourcesView: four cards with tokens, cost, work, and memory.

The cards show what the gateway reports, and nothing it doesn't (BB-440).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from hachi.tui.cockpit.base import CockpitView
from hachi.tui.theme import (
    AMBER,
    BORDER_MUTED,
    FOREGROUND,
    GREEN,
    MUTED,
    NAVY,
    SURFACE,
)

if TYPE_CHECKING:
    from textual.app import ComposeResult

    from hachi.client.models import MemorySnapshot, SpendSnapshot
    from hachi.tui.cockpit.data import CockpitData

# Color aliases matching the design
_DIM = "#6E6A74"
_BORDER = BORDER_MUTED

# ▓░ bar parameters
_BAR_WIDTH = 14
_COST_BAR_WIDTH = 8


def _bar(value: int, total: int, color: str, width: int = _BAR_WIDTH) -> Text:
    """Return a Rich Text ▓░ bar proportional to value/total."""
    filled = 0 if total <= 0 or value <= 0 else min(width, round(value / total * width))
    empty = width - filled
    t = Text()
    t.append("▓" * filled, style=color)
    t.append("░" * empty, style=_DIM)
    return t


def _fmt_k(n: int) -> str:
    """Format token count as e.g. 142k or 311k."""
    if n >= 1000:
        return f"{n // 1000}k"
    return str(n)


class MeterCard(Static):
    """A bordered card with a floating label, styled per the design."""

    DEFAULT_CSS = f"""
    MeterCard {{
        border: solid {_BORDER};
        background: {SURFACE};
        padding: 1 2;
        margin: 0;
        height: auto;
    }}
    """


class ResourcesView(CockpitView):
    """Resource / spend meter grid (2 by 2 cards).

    Four cards: tokens, cost (by model), work, memory.
    Data sources: ``CockpitData.spend()``, the task, agent, and approval lists, and
    ``CockpitData.memory()``.

    Layout: two rows of two side-by-side cards via Horizontal/Vertical containers.
    """

    view_id: ClassVar[str] = "resources"

    DEFAULT_CSS = """
    ResourcesView {
        height: 1fr;
        width: 1fr;
        background: $background;
        overflow: auto;
        padding: 1;
    }
    ResourcesView Vertical {
        width: 1fr;
        height: auto;
    }
    ResourcesView Horizontal {
        width: 1fr;
        height: auto;
    }
    ResourcesView MeterCard {
        width: 1fr;
        margin: 0 1 1 0;
    }
    """

    def compose(self) -> ComposeResult:
        """Build the 2 by 2 card grid."""
        with Vertical():
            with Horizontal():
                yield MeterCard("", id="res-tokens")
                yield MeterCard("", id="res-cost")
            with Horizontal():
                yield MeterCard("", id="res-throughput")
                yield MeterCard("", id="res-footprint")

    def populate(self, data: CockpitData) -> None:
        """Fill the four cards with what the gateway reports."""
        spend = data.spend()
        cards = {
            "#res-tokens": _tokens_text(spend) if spend else _not_loaded("tokens"),
            "#res-cost": _cost_text(spend) if spend else _not_loaded("cost"),
            "#res-throughput": _work_text(data) if spend else _not_loaded("work"),
            "#res-footprint": _memory_text(data.memory()),
        }
        for card, text in cards.items():
            self.query_one(card, MeterCard).update(text)


def _not_loaded(title: str) -> Text:
    return Text.assemble((f"{title}\n", MUTED), ("not loaded", _DIM))


def _tokens_text(spend: SpendSnapshot) -> Text:
    """Build the card with the tokens that went in and came out."""
    sent = sum(model.input_tokens for model in spend.models)
    received = sum(model.output_tokens for model in spend.models)
    total = sent + received
    t = Text()
    t.append("tokens\n", style=MUTED)
    for label, count in (("input", sent), ("output", received)):
        t.append(f"{label:<9}", style=_DIM)
        t.append(_fmt_k(count).ljust(6), style=MUTED)
        t.append_text(_bar(count, total, NAVY))
        t.append("\n")
    t.append(f"{'total':<9}", style=_DIM)
    t.append(_fmt_k(total), style=FOREGROUND)
    return t


def _cost_text(spend: SpendSnapshot) -> Text:
    """Build the card with today's cost, and the cost of each model."""
    total = sum(model.cost for model in spend.models)
    t = Text()
    t.append("cost\n", style=MUTED)
    t.append(f"${spend.today_usd:.2f} today\n", style=GREEN)
    for model in spend.models:
        share = model.cost / total if total > 0 else 0.0
        t.append(f"{model.name[:18]:<19}", style=_DIM)
        t.append(f"${model.cost:.2f} ", style=MUTED)
        t.append("█" * round(share * _COST_BAR_WIDTH), style=model.color or AMBER)
        t.append(f" {share:.0%}\n", style=MUTED)
    calls = len(spend.turns)
    if calls:
        t.append(f"model calls {calls} · ${total / calls:.4f} each", style=_DIM)
    return t


def _work_text(data: CockpitData) -> Text:
    """Build the card that counts what runs, waits, and failed."""
    agents = data.agents()
    counts = (
        ("running tasks", len(data.active_tasks())),
        ("failed tasks", len(data.failed_tasks())),
        ("agents at work", sum(1 for agent in agents if agent.status == "working")),
        ("approvals waiting", len(data.approvals())),
    )
    t = Text()
    t.append("work\n", style=MUTED)
    for label, count in counts:
        t.append(f"{label:<19}", style=_DIM)
        t.append(f"{count}\n", style=MUTED)
    return t


def _memory_text(memory: MemorySnapshot) -> Text:
    """Build the card that counts the facts in each part of the memory."""
    t = Text()
    t.append("memory (local)\n", style=MUTED)
    for group in memory.groups:
        count = len(group.facts)
        t.append(f"{group.title[:18]:<19}", style=_DIM)
        t.append(f"{count} {'fact' if count == 1 else 'facts'}\n", style=MUTED)
    if not memory.groups:
        t.append("not loaded", style=_DIM)
    return t
