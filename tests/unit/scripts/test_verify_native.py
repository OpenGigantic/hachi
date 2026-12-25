"""Test wheel verification without a compiled extension."""

from __future__ import annotations

from collections import Counter
from itertools import product
from pathlib import Path

import pytest

from hachi.core.agent import (
    ModelResponseAction,
    TurnDecisionRuntime,
    choose_model_response_action,
    default_turn_decision_runtime,
)
from hachi.core.eval import DEFAULT_REPLAY_SUITE
from scripts.verify_native import (
    compare_decisions,
    compare_replay_suite,
    console_script_path,
    missing_license_files,
    parity_inputs,
    parity_replay_cases,
    require_distribution_path,
    require_recorded_path,
)

_EDGE_REASONS = (
    None,
    "",
    "end_turn",
    "stop",
    "tool_use",
    "max_tokens",
    "length",
    "LENGTH",
    " length",
    "未知",
    "length\x00",
    "length\n",
    "\ud800",
    "\ud800length",
)


def _fake_native(*, has_text: bool, has_tool_calls: bool, stop_reason: str | None) -> str:
    return choose_model_response_action(
        has_text=has_text, has_tool_calls=has_tool_calls, stop_reason=stop_reason
    ).value


def test_parity_inputs_cover_edge_reasons_and_replay_observations() -> None:
    """Retain each replay observation even when it agrees with an edge case."""
    expected = Counter(product((False, True), (False, True), _EDGE_REASONS))
    expected.update(
        (bool(response.content), bool(response.tool_calls), response.stop_reason)
        for case in DEFAULT_REPLAY_SUITE
        for response in case.llm_script
    )

    assert Counter(parity_inputs()) >= expected


def test_compare_decisions_counts_matching_inputs() -> None:
    """Return the number of inputs checked when every action matches."""
    assert compare_decisions(choose_model_response_action, _fake_native) == len(parity_inputs())


def test_compare_decisions_reports_the_mismatching_input() -> None:
    """Report the exact inputs and actions, escaping a lone surrogate."""

    def disagree_on_surrogate(
        *, has_text: bool, has_tool_calls: bool, stop_reason: str | None
    ) -> str:
        if (has_text, has_tool_calls, stop_reason) == (True, False, "\ud800"):
            return "finish_truncated"
        return _fake_native(
            has_text=has_text, has_tool_calls=has_tool_calls, stop_reason=stop_reason
        )

    with pytest.raises(RuntimeError) as error:
        compare_decisions(choose_model_response_action, disagree_on_surrogate)

    message = str(error.value)
    assert "has_text=True, has_tool_calls=False, stop_reason='\\ud800'" in message
    assert "Python returned 'finish'" in message
    assert "native returned 'finish_truncated'" in message


def test_require_distribution_path_rejects_files_outside_the_root(tmp_path: Path) -> None:
    """Accept an installed module but reject a sibling with a shared path prefix."""
    root = tmp_path / "site-packages"
    root.mkdir()
    outside = tmp_path / "site-packages-other"
    outside.mkdir()
    installed_file = root / "main.py"
    installed_file.touch()
    other_file = outside / "main.py"
    other_file.touch()

    require_distribution_path(installed_file, root)
    with pytest.raises(RuntimeError, match="outside the distribution root"):
        require_distribution_path(other_file, root)


@pytest.mark.parametrize(("windows", "name"), [(False, "hachi"), (True, "hachi.exe")])
def test_console_script_path_uses_the_platform_name(
    tmp_path: Path, windows: bool, name: str
) -> None:
    """Find the console script in the interpreter's own scripts directory."""
    script = tmp_path / name
    script.touch()

    assert console_script_path(tmp_path, windows=windows) == script.resolve()


def test_console_script_path_reports_a_missing_script(tmp_path: Path) -> None:
    """Reject an environment that did not install the hachi entry point."""
    with pytest.raises(RuntimeError, match="console script was not found"):
        console_script_path(tmp_path, windows=False)


def test_console_script_path_ignores_a_checkout_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Resolve the environment script even when the checkout has a hachi launcher."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "hachi.bat").write_text("@echo off\n", encoding="utf-8")
    scripts = tmp_path / "env" / "Scripts"
    scripts.mkdir(parents=True)
    script = scripts / "hachi.exe"
    script.touch()
    monkeypatch.chdir(checkout)

    assert console_script_path(scripts, windows=True) == script.resolve()


def test_require_recorded_path_rejects_unlisted_files(tmp_path: Path) -> None:
    """Reject a file that shares a directory but not the distribution record."""
    recorded = tmp_path / "recorded.py"
    unlisted = tmp_path / "unlisted.py"
    recorded.touch()
    unlisted.touch()

    require_recorded_path(recorded, [recorded])
    with pytest.raises(RuntimeError, match="not listed in the distribution record"):
        require_recorded_path(unlisted, [recorded])


def test_missing_license_files_reports_missing_names() -> None:
    """Require both the license and notice entries in a native wheel."""
    recorded = [
        "hachi_native/__init__.py",
        "hachi_og_native-0.0.0.dist-info/licenses/LICENSE",
        "hachi_og_native-0.0.0.dist-info/licenses/NOTICE",
    ]
    assert missing_license_files(recorded) == []
    assert missing_license_files(recorded[:-1]) == ["NOTICE"]


def test_compare_replay_suite_passes_for_matching_adapter() -> None:
    """Return the replay case count when both runtimes produce matching traces."""
    assert compare_replay_suite(
        default_turn_decision_runtime(), default_turn_decision_runtime()
    ) == len(parity_replay_cases())


def test_parity_replay_cases_cover_both_output_limit_reasons() -> None:
    """Include truncated, empty, and tool-call traces at an output limit."""
    cases = parity_replay_cases()
    reasons = {response.stop_reason for case in cases for response in case.llm_script}
    assert len(cases) == len(DEFAULT_REPLAY_SUITE) + 4
    assert {"max_tokens", "length"} <= reasons


def test_compare_replay_suite_reports_first_divergent_case() -> None:
    """Report the first replay case whose trace diverges under the candidate runtime."""

    def _fail_decision(
        *, has_text: bool, has_tool_calls: bool, stop_reason: str | None
    ) -> ModelResponseAction:
        del has_text, has_tool_calls, stop_reason
        raise RuntimeError("boom")

    failing_runtime = TurnDecisionRuntime(backend="native", choose_action=_fail_decision)
    with pytest.raises(RuntimeError) as error:
        compare_replay_suite(default_turn_decision_runtime(), failing_runtime)

    message = str(error.value)
    assert "Replay trace mismatch" in message
    assert DEFAULT_REPLAY_SUITE[0].case.name in message
