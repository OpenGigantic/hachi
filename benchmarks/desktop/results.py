"""Sum up the trials: for each stage, the spread of what each part of the app costs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from benchmarks.desktop.figures import Spread, spread
from benchmarks.desktop.processes import Role
from benchmarks.desktop.sampling import RoleCost
from benchmarks.desktop.scenario import Measurement, Stage, Trial
from benchmarks.desktop.soak import Growth, Soak, measure_growth

NO_COST = RoleCost(mean_mb=0.0, peak_mb=0.0, processes=0, cpu_percent=0.0, wakeups_per_s=0.0)
SHELL_ROLES = tuple(role for role in Role if role != Role.GATEWAY)


@dataclass(frozen=True, slots=True)
class CostSpread:
    """What one part of the app costs at a stage, over all trials."""

    mean_mb: Spread
    peak_mb: Spread
    processes: Spread
    cpu_percent: Spread
    wakeups_per_s: Spread


@dataclass(frozen=True, slots=True)
class StageSummary:
    """One stage over all trials. The shell is everything but the gateway."""

    shell_mb: Spread
    roles: Mapping[Role, CostSpread]
    elements: int
    discarded: int
    load: Spread


@dataclass(frozen=True, slots=True)
class Summary:
    """The result of all trials with the app, or with Chrome."""

    start_seconds: Spread | None
    reopen_seconds: Spread | None
    stages: Mapping[Stage, StageSummary]


def summarize_trials(trials: Sequence[Trial]) -> Summary:
    """Put the trials together, stage by stage."""
    starts = [trial.start_seconds for trial in trials if trial.start_seconds is not None]
    reopens = [trial.reopen_seconds for trial in trials if trial.reopen_seconds is not None]
    by_stage: dict[Stage, list[Measurement]] = {}
    for trial in trials:
        for measurement in trial.measurements:
            by_stage.setdefault(measurement.stage, []).append(measurement)
    return Summary(
        start_seconds=spread(starts) if starts else None,
        reopen_seconds=spread(reopens) if reopens else None,
        stages={stage: _summarize_stage(found) for stage, found in by_stage.items()},
    )


def summarize_soak(soak: Soak) -> dict[Role, Growth]:
    """Return how fast each role that has a process all along grows."""
    points = (*soak.in_use, *soak.at_rest)
    lasting = [role for role in Role if all(role in point.mean_mb for point in points)]
    return {role: measure_growth(soak, role) for role in lasting}


def _summarize_stage(measurements: Sequence[Measurement]) -> StageSummary:
    present = [role for role in Role if any(role in item.roles for item in measurements)]
    shell = [sum(_cost(item, role).mean_mb for role in SHELL_ROLES) for item in measurements]
    return StageSummary(
        shell_mb=spread(shell),
        roles={
            role: _summarize_costs([_cost(item, role) for item in measurements]) for role in present
        },
        elements=max(item.elements for item in measurements),
        discarded=sum(item.discarded for item in measurements),
        load=spread([item.load for item in measurements]),
    )


def _cost(measurement: Measurement, role: Role) -> RoleCost:
    return measurement.roles.get(role, NO_COST)


def _summarize_costs(costs: Sequence[RoleCost]) -> CostSpread:
    return CostSpread(
        mean_mb=spread([cost.mean_mb for cost in costs]),
        peak_mb=spread([cost.peak_mb for cost in costs]),
        processes=spread([cost.processes for cost in costs]),
        cpu_percent=spread([cost.cpu_percent for cost in costs]),
        wakeups_per_s=spread([cost.wakeups_per_s for cost in costs]),
    )
