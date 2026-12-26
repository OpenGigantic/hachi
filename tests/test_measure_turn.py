"""
Tests for the offline measurement harness.

Asserts that ``count_prompt_tokens`` is:
  1. Deterministic (same result on repeated calls with the same registry).
  2. Structurally correct (all expected keys present, reasonable types).
  3. Within ±10 % of ``OFFLINE_BASELINE_TOKENS``.
  4. Counts every core tool.

No live API calls.  The HACHI_DISABLE_DOTENV_AUTOLOAD guard is set by the script
module on import, so conftest's existing guard is not double-applied.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

_SHIPPED_BRAIN_FILE = Path(__file__).parent.parent / "src/hachi/default_skills/brain.og"
_TOLERANCE = 0.10


@pytest.fixture(scope="module")
def registry():
    """Pre-built core registry, built once per module to speed up the suite."""
    from scripts.measure_turn import build_core_registry

    return build_core_registry()


@pytest.fixture(scope="module")
def brain_content() -> str:
    """The system prompt that Hachi ships."""
    return _SHIPPED_BRAIN_FILE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def offline_metrics(registry, brain_content) -> dict[str, Any]:
    from scripts.measure_turn import count_prompt_tokens

    return count_prompt_tokens(brain_content=brain_content, registry=registry)


# ---------------------------------------------------------------------------
# Structural tests
# ---------------------------------------------------------------------------


def test_offline_returns_expected_keys(offline_metrics: dict[str, Any]) -> None:
    expected = {
        "method",
        "system_tokens",
        "tool_tokens",
        "user_tokens",
        "total_tokens",
        "core_tool_count",
        "brain_content_bytes",
        "tool_json_bytes",
    }
    assert expected <= offline_metrics.keys(), f"Missing keys: {expected - offline_metrics.keys()}"


def test_offline_method_is_offline(offline_metrics: dict[str, Any]) -> None:
    assert offline_metrics["method"] == "offline"


def test_offline_all_token_counts_positive(offline_metrics: dict[str, Any]) -> None:
    for key in ("system_tokens", "tool_tokens", "user_tokens", "total_tokens"):
        assert offline_metrics[key] > 0, f"{key} must be > 0, got {offline_metrics[key]}"


def test_offline_total_equals_sum(offline_metrics: dict[str, Any]) -> None:
    expected = (
        offline_metrics["system_tokens"]
        + offline_metrics["tool_tokens"]
        + offline_metrics["user_tokens"]
    )
    assert offline_metrics["total_tokens"] == expected


# ---------------------------------------------------------------------------
# Determinism test
# ---------------------------------------------------------------------------


def test_offline_is_deterministic(brain_content: str, registry) -> None:
    from scripts.measure_turn import count_prompt_tokens

    m1 = count_prompt_tokens(brain_content=brain_content, registry=registry)
    m2 = count_prompt_tokens(brain_content=brain_content, registry=registry)
    assert m1["total_tokens"] == m2["total_tokens"], "offline count must be deterministic"
    assert m1["core_tool_count"] == m2["core_tool_count"]


# ---------------------------------------------------------------------------
# Core-tool count guard
# ---------------------------------------------------------------------------


def test_every_core_tool_is_counted(registry) -> None:
    """BB-1145: the script left out 5 of 24 core tools, so the limit on the size didn't hold."""
    from hachi.gateway.orchestrator import _CORE_TOOL_NAMES

    counted = {schema["name"] for schema in registry.get_schemas(active_groups=set())}

    assert counted == _CORE_TOOL_NAMES


def test_offline_core_tool_count_at_least_18(offline_metrics: dict[str, Any]) -> None:
    """OS (4) + OG (6-8) + use_tools (1) + memory (6) + session (1) = ≥18 core tools."""
    count = offline_metrics["core_tool_count"]
    assert count >= 18, f"Expected ≥18 core tools, got {count}"


# ---------------------------------------------------------------------------
# Tolerance vs the recorded baseline
# ---------------------------------------------------------------------------


def test_offline_total_within_tolerance_of_the_baseline(offline_metrics: dict[str, Any]) -> None:
    """A larger deviation means that brain.og or the set of core tools changed a lot."""
    from scripts.measure_turn import OFFLINE_BASELINE_TOKENS

    total = offline_metrics["total_tokens"]
    lo = OFFLINE_BASELINE_TOKENS * (1 - _TOLERANCE)
    hi = OFFLINE_BASELINE_TOKENS * (1 + _TOLERANCE)
    assert lo <= total <= hi, (
        f"Offline token estimate {total:,} is outside ±{_TOLERANCE:.0%} of the "
        f"baseline {OFFLINE_BASELINE_TOKENS:,} (expected {lo:.0f}–{hi:.0f})"
    )


# ---------------------------------------------------------------------------
# _estimate_tokens unit test
# ---------------------------------------------------------------------------


def test_estimate_tokens_ascii() -> None:
    from scripts.measure_turn import _estimate_tokens

    text = "Hello world"  # 11 bytes → 2 tokens
    assert _estimate_tokens(text) == 2


def test_estimate_tokens_empty_returns_one() -> None:
    from scripts.measure_turn import _estimate_tokens

    assert _estimate_tokens("") == 1  # min(1, ...) guard


def test_estimate_tokens_longer_text() -> None:
    from scripts.measure_turn import _estimate_tokens

    text = "a" * 400  # 400 bytes → 100 tokens
    assert _estimate_tokens(text) == 100
