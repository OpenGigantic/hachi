"""Print the results as tables, and save them as JSON."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from benchmarks.desktop.budgets import Budget
from benchmarks.desktop.environment import Environment
from benchmarks.desktop.figures import Spread
from benchmarks.desktop.processes import Role
from benchmarks.desktop.results import StageSummary, Summary
from benchmarks.desktop.soak import Growth

SCHEMA_VERSION = 1
METHOD = {
    "footprint": (
        "phys_footprint from proc_pid_rusage, in MB of 1024 * 1024 bytes, the figure that "
        "Activity Monitor shows. Resident sizes are never added up."
    ),
    "attribution": (
        "The app starts as its own responsible process, and every process that macOS holds it "
        "responsible for counts, WebKit's helpers included. The gateway and what it starts are "
        "counted apart. shell_mb is everything but the gateway."
    ),
    "window": (
        "Each stage settles for 10 s and is then read every 0.5 s for 10 s. mean_mb and peak_mb "
        "are the mean and the highest value of that window; median, min, and max are over trials."
    ),
    "visibility": (
        "At a stage with a visible window, document.visibilityState has to be visible all "
        "along. Otherwise the measurement is thrown away, counted in discarded, and taken again."
    ),
    "work": (
        "A driver in the page clicks the sidebar and sends messages. A model on this computer "
        "streams the same 700 characters for each, so no network and no real model take part."
    ),
    "start": (
        "Seconds from starting the app's process until the sidebar and the message field exist. "
        "TERM is set, so the app doesn't ask the login shell for its environment."
    ),
    "soak": (
        "Rounds of a new conversation, 10 turns, and 4 pages, then the hidden window at rest. "
        "Growth is the median slope between any two points after the first third."
    ),
    "chrome": (
        "The same web UI from hachi serve, in a Chrome with a profile of its own and one empty "
        "tab. The stage empty browser is before the web UI opened."
    ),
}


@dataclass(frozen=True, slots=True)
class Results:
    """Everything that one run of the benchmark found."""

    environment: Environment
    app: Summary | None
    chrome: Summary | None
    soak: Mapping[Role, Growth] | None


def save_results(results: Results, budgets: Sequence[Budget], path: Path) -> None:
    """Write the results, how they were measured, and the budgets that apply to them."""
    document = {
        "schema_version": SCHEMA_VERSION,
        "environment": asdict(results.environment),
        "reproduce": f"uv run python -m benchmarks.desktop --output {path}",
        "method": METHOD,
        "app": asdict(results.app) if results.app else None,
        "chrome": asdict(results.chrome) if results.chrome else None,
        "soak": {role: asdict(growth) for role, growth in (results.soak or {}).items()},
        "budgets": [asdict(budget) for budget in budgets],
    }
    path.write_text(json.dumps(_round(document), indent=2) + "\n", encoding="utf-8")


def format_results(results: Results) -> str:
    """Return the results as tables for a terminal."""
    lines: list[str] = []
    for name, summary in (("Desktop app", results.app), ("Chrome", results.chrome)):
        if summary is not None:
            lines += [f"{name}: MB as median (min-max) of the trials", *_format_stages(summary), ""]
    if results.app is not None and results.app.start_seconds and results.app.reopen_seconds:
        lines.append(f"Start to usable UI: {_format_spread(results.app.start_seconds, 2)} s")
        lines.append(f"Window opened again: {_format_spread(results.app.reopen_seconds, 2)} s")
        lines.append("")
    if results.soak is not None:
        lines.append(f"{'soak':<10}{'MB per 100 turns':>18}{'MB per hour at rest':>22}")
        lines += [
            f"{role:<10}{growth.mb_per_100_turns:>18.2f}{growth.mb_per_hour_at_rest:>22.2f}"
            for role, growth in results.soak.items()
        ]
    return "\n".join(lines).rstrip()


def _format_stages(summary: Summary) -> Iterator[str]:
    columns = "".join(f"{name:>17}" for name in ("shell", *Role))
    yield f"{'stage':<22}{columns}{'CPU %':>8}{'wakeups/s':>11}{'load':>6}"
    for stage, found in summary.stages.items():
        cells = [_format_spread(found.shell_mb)]
        cells += [
            _format_spread(found.roles[role].mean_mb) if role in found.roles else ""
            for role in Role
        ]
        columns = "".join(f"{cell:>17}" for cell in cells)
        cpu, wakeups = _add_activity(found)
        yield f"{stage:<22}{columns}{cpu:>8.2f}{wakeups:>11.0f}{found.load.median:>6.0f}"


def _add_activity(stage: StageSummary) -> tuple[float, float]:
    roles = stage.roles.values()
    cpu = sum(cost.cpu_percent.median for cost in roles)
    return cpu, sum(cost.wakeups_per_s.median for cost in roles)


def _format_spread(value: Spread, digits: int = 0) -> str:
    return f"{value.median:.{digits}f} ({value.min:.{digits}f}-{value.max:.{digits}f})"


def _round(value: object) -> object:
    if isinstance(value, float):
        return round(value, 2)
    if isinstance(value, dict):
        return {key: _round(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_round(item) for item in value]
    return value
