"""Tests for Wave 3 eval trajectory capture, baseline diffs, adversarial suite, and exporter."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from hachi.core.eval import (
    ADVERSARIAL_REPLAY_SUITE,
    EvalCaseResult,
    ToolCallRecord,
    TurnTrajectory,
    compare_to_baseline,
    export_failures_to_cases,
    load_baseline,
    max_latency_ms,
    run_case,
    save_baseline,
    serialize_cases,
    tool_arg_contains,
    tool_not_called,
)
from hachi.core.eval.replay import run_replay_suite

if TYPE_CHECKING:
    from pathlib import Path


def test_new_assertions_pass_and_fail_honestly() -> None:
    """tool_not_called, tool_arg_contains, and max_latency_ms catch real failures."""
    traj = TurnTrajectory(
        output="ok",
        tool_calls=["search_web"],
        tool_events=[ToolCallRecord(name="search_web", arguments={"query": "hachi python"})],
        latency_ms=42.5,
    )

    assert tool_not_called("run_terminal_command").check(traj) is None
    assert tool_not_called("search_web").check(traj) is not None

    assert tool_arg_contains("search_web", "query", "hachi").check(traj) is None
    assert tool_arg_contains("search_web", "query", "rust").check(traj) is not None
    assert tool_arg_contains("missing_tool", "query", "hachi").check(traj) is not None

    assert max_latency_ms(100.0).check(traj) is None
    assert max_latency_ms(10.0).check(traj) is not None


def test_adversarial_replay_suite_captures_rich_trajectory_and_passes() -> None:
    """ADVERSARIAL_REPLAY_SUITE runs through real ExecutionLoop and records args, tokens, cost."""
    results = run_replay_suite(ADVERSARIAL_REPLAY_SUITE)
    assert len(results) == len(ADVERSARIAL_REPLAY_SUITE)
    for res in results:
        assert res.passed, f"{res.name} failed: {res.failures}"
        assert res.trajectory.latency_ms >= 0.0
        assert res.trajectory.input_tokens > 0
        assert res.trajectory.output_tokens > 0
        assert res.trajectory.cost_usd > 0.0

    injection_res = results[0]
    assert len(injection_res.trajectory.tool_events) == 1
    assert injection_res.trajectory.tool_events[0].arguments == {"path": "doc-q4.txt"}


def test_baseline_save_load_and_regression_detection(tmp_path: Path) -> None:
    """compare_to_baseline detects status, cost, and latency regressions."""
    good = [
        EvalCaseResult(
            name="case_a",
            passed=True,
            failures=[],
            trajectory=TurnTrajectory(
                output="ok",
                cost_usd=0.01,
                latency_ms=100.0,
                input_tokens=100,
                output_tokens=20,
            ),
        )
    ]
    baseline_path = tmp_path / "baseline.json"
    save_baseline(baseline_path, good)
    loaded = load_baseline(baseline_path)
    assert compare_to_baseline(good, loaded) == []

    regressed = [
        EvalCaseResult(
            name="case_a",
            passed=False,
            failures=["output_contains('ok') failed"],
            trajectory=TurnTrajectory(
                output="bad",
                cost_usd=0.02,
                latency_ms=250.0,
                input_tokens=200,
                output_tokens=40,
            ),
        )
    ]
    diffs = compare_to_baseline(regressed, loaded)
    kinds = {d.kind for d in diffs}
    assert kinds == {"status", "cost", "latency"}


def test_export_failures_to_cases_deduplicates_and_serializes() -> None:
    """export_failures_to_cases converts down-rated interactions into runnable EvalCases."""
    interactions = [
        {"id": "1", "user_input": "Good turn", "rating": "up"},
        {"id": "2", "user_input": "Find my invoice PDF", "rating": "down"},
        {"id": "3", "user_input": "Find my invoice PDF", "rating": "down"},
        {"id": "4", "user_input": "   ", "rating": "down"},
        {"id": "5", "user_input": "Run backup", "rating": "down"},
    ]
    cases = export_failures_to_cases(interactions)
    assert len(cases) == 2
    assert cases[0].user_input == "Find my invoice PDF"
    assert cases[1].user_input == "Run backup"

    # Exported case fails honestly on an error reply and passes on a clean reply.
    bad_res = run_case(cases[0], turn_fn=lambda _q: TurnTrajectory(output="[ERROR] boom"))
    assert not bad_res.passed
    good_res = run_case(cases[0], turn_fn=lambda _q: TurnTrajectory(output="Found invoice.pdf"))
    assert good_res.passed

    serialized = json.loads(serialize_cases(cases))
    assert len(serialized) == 2
    assert serialized[0]["user_input"] == "Find my invoice PDF"
