"""Measure what the processes of an app cost over a few seconds."""

from __future__ import annotations

import os
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import fmean

from benchmarks.desktop.processes import Role, Usage, attribute, list_processes, read_usage

_SAMPLE_PAUSE_S = 0.5


@dataclass(frozen=True, slots=True)
class Snapshot:
    """What every process of the app costs at one moment."""

    taken_at: float
    processes: Mapping[int, tuple[Role, Usage]]

    def footprint_mb(self, *roles: Role) -> float:
        """Add up the footprint of the processes that have one of `roles`."""
        return sum(usage.footprint_mb for role, usage in self.processes.values() if role in roles)


@dataclass(frozen=True, slots=True)
class RoleCost:
    """What the processes with one role cost over a window of time.

    The mean is the figure to compare. WebKit's drawing process gains and loses about 75 MB every
    few seconds while something on the page moves, so a single reading says little.
    """

    mean_mb: float
    peak_mb: float
    processes: int
    cpu_percent: float
    wakeups_per_s: float


def take_snapshot(app: int, gateway: int) -> Snapshot:
    """Read what each process of the app and its gateway costs now."""
    roles = attribute(list_processes(), app, gateway)
    usages = {pid: (role, read_usage(pid)) for pid, role in roles.items()}
    alive = {pid: (role, usage) for pid, (role, usage) in usages.items() if usage is not None}
    return Snapshot(time.monotonic(), alive)


def watch(app: int, gateway: int, seconds: float) -> list[Snapshot]:
    """Take snapshots for a while."""
    snapshots = [take_snapshot(app, gateway)]
    while snapshots[-1].taken_at - snapshots[0].taken_at < seconds:
        time.sleep(_SAMPLE_PAUSE_S)
        snapshots.append(take_snapshot(app, gateway))
    return snapshots


def summarize_roles(snapshots: Sequence[Snapshot]) -> dict[Role, RoleCost]:
    """Turn the snapshots of a window of time into what each role cost.

    A process that starts or ends within the window counts for its memory, but not for its CPU
    time and wakeups, which are the difference between the first snapshot and the last.
    """
    first, last = snapshots[0], snapshots[-1]
    elapsed = last.taken_at - first.taken_at
    cpu_seconds: defaultdict[Role, float] = defaultdict(float)
    wakeups: defaultdict[Role, int] = defaultdict(int)
    for pid, (role, after) in last.processes.items():
        if pid in first.processes:
            before = first.processes[pid][1]
            cpu_seconds[role] += after.cpu_seconds - before.cpu_seconds
            wakeups[role] += after.wakeups - before.wakeups
    costs = {}
    for role in Role:
        footprints = [snapshot.footprint_mb(role) for snapshot in snapshots]
        if any(footprints):
            costs[role] = RoleCost(
                mean_mb=fmean(footprints),
                peak_mb=max(footprints),
                processes=sum(found == role for found, _ in last.processes.values()),
                cpu_percent=100 * cpu_seconds[role] / elapsed,
                wakeups_per_s=wakeups[role] / elapsed,
            )
    return costs


def read_load() -> float:
    """Return how many processes wanted to run in the last minute, on average."""
    return os.getloadavg()[0]
