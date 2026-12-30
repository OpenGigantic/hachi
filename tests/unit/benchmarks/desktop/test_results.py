"""Tests for summing up trials, the soak's growth, and the budgets."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from benchmarks.desktop.budgets import BUDGETS, Budget, collect_figures, find_excesses
from benchmarks.desktop.environment import Environment
from benchmarks.desktop.processes import Role
from benchmarks.desktop.report import Results, save_results
from benchmarks.desktop.results import Summary, summarize_soak, summarize_trials
from benchmarks.desktop.sampling import RoleCost
from benchmarks.desktop.scenario import Measurement, Stage, Trial
from benchmarks.desktop.soak import Point, Soak


def _create_trial(app_mb: float, content_mb: float) -> Trial:
    roles = {
        Role.APP: RoleCost(app_mb, app_mb, 1, cpu_percent=2.0, wakeups_per_s=300.0),
        Role.GATEWAY: RoleCost(110.0, 110.0, 1, cpu_percent=1.0, wakeups_per_s=20.0),
    }
    if content_mb:
        roles[Role.CONTENT] = RoleCost(content_mb, content_mb, 1, cpu_percent=1.0, wakeups_per_s=5)
    idle = Measurement(Stage.IDLE, roles, elements=267, discarded=1, load=4.0)
    return Trial(start_seconds=1.5, reopen_seconds=0.4, measurements=(idle,))


def _summarize() -> Summary:
    return summarize_trials([_create_trial(30, 60), _create_trial(28, 70), _create_trial(29, 0)])


def test_the_shell_is_everything_but_the_gateway_in_each_trial() -> None:
    idle = _summarize().stages[Stage.IDLE]

    assert (idle.shell_mb.min, idle.shell_mb.median, idle.shell_mb.max) == (29, 90, 98)
    assert idle.roles[Role.GATEWAY].mean_mb.median == 110.0
    assert idle.roles[Role.CONTENT].mean_mb.min == 0.0
    assert idle.discarded == 3


def test_a_figure_over_its_budget_is_named_and_others_are_not() -> None:
    figures = collect_figures(_summarize(), None)
    budgets = [
        Budget("idle: shell MB", 80),
        Budget("idle: gateway MB", 110),
        Budget("idle: shell CPU %", 5),
        # This stage wasn't measured.
        Budget("window closed: shell MB", 1),
    ]

    assert find_excesses(figures, budgets) == ["idle: shell MB: 90.00 is over the budget of 80"]


def test_a_second_page_process_is_over_the_budget() -> None:
    page = RoleCost(mean_mb=56.0, peak_mb=58.0, processes=1, cpu_percent=0.3, wakeups_per_s=15)
    both = replace(page, mean_mb=78.0, processes=3)
    gateway = RoleCost(96.0, 96.0, 1, cpu_percent=0.1, wakeups_per_s=20)

    def check(content: RoleCost) -> list[str]:
        roles = {Role.CONTENT: content, Role.GATEWAY: gateway}
        idle = Measurement(Stage.IDLE, roles, elements=267, discarded=0, load=4.0)
        summary = summarize_trials([Trial(1.5, 0.4, (idle,))])
        return find_excesses(collect_figures(summary, None), BUDGETS)

    assert check(page) == []
    assert check(both) == [
        "idle: content MB: 78.00 is over the budget of 63",
        "idle: content processes: 3.00 is over the budget of 1",
    ]


def test_the_saved_results_keep_the_version_of_chrome_and_its_figures(tmp_path: Path) -> None:
    environment = Environment(
        captured_at="2026-12-29T00:00:00+00:00",
        hachi_version="0.4.1",
        git_commit="abc",
        has_uncommitted_changes=False,
        os="macOS 27.4",
        arch="arm64",
        cpu_count=15,
        memory_gb=24.0,
        safari="27.4",
        chrome="156.0",
    )
    results = Results(environment, app=None, chrome=_summarize(), soak=None)

    save_results(results, BUDGETS, tmp_path / "results.json")

    saved = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert saved["environment"]["chrome"] == "156.0"
    assert saved["chrome"]["stages"]["idle"]["shell_mb"]["median"] == 90
    assert saved["app"] is None


def test_the_soak_leaves_out_the_growth_of_the_first_third() -> None:
    warm_up = [Point(10 * n, n / 60, {Role.CONTENT: 50.0 + 20 * n}) for n in range(1, 4)]
    later = [Point(10 * n, n / 60, {Role.CONTENT: 110.0 + 0.5 * n}) for n in range(4, 10)]
    at_rest = [Point(90, 1 + n / 60, {Role.CONTENT: 100.0 - 0.1 * n}) for n in range(9)]

    growth = summarize_soak(Soak((*warm_up, *later), tuple(at_rest)))

    assert growth[Role.CONTENT].mb_per_100_turns == pytest.approx(5.0)
    assert growth[Role.CONTENT].mb_per_hour_at_rest == pytest.approx(-6.0)


def test_a_role_without_a_process_all_along_has_no_growth() -> None:
    points = tuple(Point(n, n / 60, {Role.APP: 30.0}) for n in range(1, 7))
    with_helper = Point(7, 7 / 60, {Role.APP: 30.0, Role.OTHER: 5.0})

    assert set(summarize_soak(Soak(points, (*points, with_helper)))) == {Role.APP}
