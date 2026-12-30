"""The most that the app may cost, and the check that a run stays within it."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from benchmarks.desktop.processes import Role
from benchmarks.desktop.results import Summary
from benchmarks.desktop.soak import Growth


@dataclass(frozen=True, slots=True)
class Budget:
    """The most that one figure may be, as the median of the trials."""

    figure: str
    limit: float


# A limit is the highest of at least three trials plus 10%, rounded up, because the load of the
# computer moves a median less than that. A figure with fewer trials has no budget. The three
# trials are in docs/reference/desktop-benchmark.md. The page's budget at idle is the one that
# notices a second page process: the shell also holds WebKit's drawing memory, which changes by
# more than such a process costs.
BUDGETS = (
    Budget("idle: shell MB", 130),
    Budget("idle: content MB", 63),
    Budget("idle: content processes", 1),
    Budget("idle: gateway MB", 107),
    Budget("idle: shell CPU %", 0.4),
    Budget("30 turns: shell MB", 246),
    Budget("30 turns: content MB", 137),
    Budget("30 turns: gateway MB", 121),
    Budget("window closed: shell MB", 42),
)


def collect_figures(app: Summary | None, soak: Mapping[Role, Growth] | None) -> dict[str, float]:
    """Return the figures that can have a budget, by name."""
    figures = {}
    if app is not None:
        if app.start_seconds and app.reopen_seconds:
            figures["start: seconds"] = app.start_seconds.median
            figures["reopen: seconds"] = app.reopen_seconds.median
        for stage, found in app.stages.items():
            shell = [cost for role, cost in found.roles.items() if role != Role.GATEWAY]
            figures[f"{stage}: shell MB"] = found.shell_mb.median
            figures[f"{stage}: gateway MB"] = found.roles[Role.GATEWAY].mean_mb.median
            if Role.CONTENT in found.roles:
                content = found.roles[Role.CONTENT]
                figures[f"{stage}: content MB"] = content.mean_mb.median
                figures[f"{stage}: content processes"] = content.processes.median
            figures[f"{stage}: shell CPU %"] = sum(cost.cpu_percent.median for cost in shell)
    for role, growth in (soak or {}).items():
        figures[f"soak: {role} MB per 100 turns"] = growth.mb_per_100_turns
        figures[f"soak: {role} MB per hour at rest"] = growth.mb_per_hour_at_rest
    return figures


def find_excesses(figures: Mapping[str, float], budgets: Sequence[Budget]) -> list[str]:
    """Return a line for each figure that is over its budget. Figures not measured don't count."""
    return [
        f"{budget.figure}: {figures[budget.figure]:.2f} is over the budget of {budget.limit:g}"
        for budget in budgets
        if figures.get(budget.figure, 0.0) > budget.limit
    ]
