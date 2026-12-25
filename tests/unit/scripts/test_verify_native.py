"""Test wheel verification without a compiled extension."""

from __future__ import annotations

from collections import Counter
from itertools import product
from pathlib import Path

import pytest

from hachi.core.agent._model_response import choose_model_response_action
from hachi.core.eval.corpus import DEFAULT_REPLAY_SUITE
from scripts.verify_native import (
    compare_decisions,
    console_script_path,
    parity_inputs,
    require_distribution_path,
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
