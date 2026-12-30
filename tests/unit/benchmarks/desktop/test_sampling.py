"""Tests for turning snapshots into what each role costs."""

from __future__ import annotations

import pytest

from benchmarks.desktop.processes import Role, Usage
from benchmarks.desktop.sampling import RoleCost, Snapshot, summarize_roles


def test_a_role_costs_the_sum_of_its_processes_over_the_window() -> None:
    snapshots = [
        Snapshot(
            0.0,
            {
                1: (Role.CONTENT, Usage(50.0, 10.0, 100)),
                2: (Role.CONTENT, Usage(10.0, 1.0, 5)),
                3: (Role.GPU, Usage(20.0, 1.0, 0)),
            },
        ),
        Snapshot(
            10.0,
            {
                1: (Role.CONTENT, Usage(60.0, 10.5, 300)),
                2: (Role.CONTENT, Usage(20.0, 1.5, 15)),
                3: (Role.GPU, Usage(95.0, 1.0, 0)),
            },
        ),
    ]

    costs = summarize_roles(snapshots)

    content = costs.pop(Role.CONTENT)
    assert (content.mean_mb, content.peak_mb, content.processes) == (70.0, 80.0, 2)
    assert content.cpu_percent == pytest.approx(10.0)
    assert content.wakeups_per_s == pytest.approx(21.0)
    assert costs == {Role.GPU: RoleCost(57.5, 95.0, 1, 0.0, 0.0)}


def test_a_process_that_started_within_the_window_adds_no_cpu_time() -> None:
    snapshots = [
        Snapshot(0.0, {1: (Role.APP, Usage(30.0, 5.0, 10))}),
        Snapshot(
            2.0,
            {1: (Role.APP, Usage(30.0, 5.0, 10)), 2: (Role.CONTENT, Usage(40.0, 3.0, 900))},
        ),
    ]

    content = summarize_roles(snapshots)[Role.CONTENT]

    assert content == RoleCost(
        mean_mb=20.0, peak_mb=40.0, processes=1, cpu_percent=0.0, wakeups_per_s=0.0
    )
