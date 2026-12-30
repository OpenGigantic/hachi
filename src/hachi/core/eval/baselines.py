"""Cost, latency, and pass-rate baseline diffing for eval runs."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from hachi.core.eval.runner import EvalCaseResult


@dataclass(frozen=True, slots=True)
class CaseBaseline:
    """Recorded metrics for one eval case at a known-good commit."""

    name: str
    passed: bool
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    total_tokens: int = 0


@dataclass(frozen=True, slots=True)
class BaselineRegression:
    """One detected regression between a current eval run and a saved baseline."""

    case_name: str
    kind: str  # "status" | "cost" | "latency"
    baseline_value: float | bool
    current_value: float | bool
    message: str


def extract_baselines(results: Sequence[EvalCaseResult]) -> dict[str, CaseBaseline]:
    """Convert eval results into a baseline dictionary keyed by case name."""
    baselines: dict[str, CaseBaseline] = {}
    for res in results:
        traj = res.trajectory
        total_tokens = traj.input_tokens + traj.output_tokens + traj.cache_read_tokens
        baselines[res.name] = CaseBaseline(
            name=res.name,
            passed=res.passed,
            cost_usd=round(traj.cost_usd, 6),
            latency_ms=round(traj.latency_ms, 2),
            total_tokens=total_tokens,
        )
    return baselines


def save_baseline(path: Path, results: Sequence[EvalCaseResult]) -> None:
    """Write eval case baselines as formatted JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = [asdict(item) for item in extract_baselines(results).values()]
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def load_baseline(path: Path) -> dict[str, CaseBaseline]:
    """Read eval case baselines from a JSON file written by :func:`save_baseline`."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"Baseline file {path} must contain a JSON array.")
    return {
        str(item["name"]): CaseBaseline(
            name=str(item["name"]),
            passed=bool(item["passed"]),
            cost_usd=float(item.get("cost_usd", 0.0)),
            latency_ms=float(item.get("latency_ms", 0.0)),
            total_tokens=int(item.get("total_tokens", 0)),
        )
        for item in raw
        if isinstance(item, dict) and "name" in item
    }


def compare_to_baseline(
    results: Sequence[EvalCaseResult],
    baseline: dict[str, CaseBaseline],
    *,
    max_cost_regression_pct: float = 25.0,
    max_latency_regression_pct: float = 50.0,
    min_baseline_latency_ms: float = 10.0,
) -> list[BaselineRegression]:
    """Compare current eval results against a saved baseline and return regressions.

    Flags:
    - Any case that previously passed and now fails (``kind="status"``).
    - Cost increases above *max_cost_regression_pct* when baseline cost > 0.
    - Latency increases above *max_latency_regression_pct* when baseline latency >=
      *min_baseline_latency_ms* (avoids noisy sub-10 ms timer jitter).
    """
    regressions: list[BaselineRegression] = []
    for res in results:
        prev = baseline.get(res.name)
        if prev is None:
            continue
        if prev.passed and not res.passed:
            regressions.append(
                BaselineRegression(
                    case_name=res.name,
                    kind="status",
                    baseline_value=True,
                    current_value=False,
                    message=f"{res.name}: regressed from pass to fail ({res.failures})",
                )
            )
        cur_cost = res.trajectory.cost_usd
        if prev.cost_usd > 0 and cur_cost > prev.cost_usd * (1.0 + max_cost_regression_pct / 100.0):
            pct = ((cur_cost - prev.cost_usd) / prev.cost_usd) * 100.0
            regressions.append(
                BaselineRegression(
                    case_name=res.name,
                    kind="cost",
                    baseline_value=prev.cost_usd,
                    current_value=cur_cost,
                    message=(
                        f"{res.name}: cost rose {pct:.1f}% "
                        f"(${prev.cost_usd:.6f} -> ${cur_cost:.6f})"
                    ),
                )
            )
        cur_lat = res.trajectory.latency_ms
        if prev.latency_ms >= min_baseline_latency_ms and cur_lat > prev.latency_ms * (
            1.0 + max_latency_regression_pct / 100.0
        ):
            pct = ((cur_lat - prev.latency_ms) / prev.latency_ms) * 100.0
            regressions.append(
                BaselineRegression(
                    case_name=res.name,
                    kind="latency",
                    baseline_value=prev.latency_ms,
                    current_value=cur_lat,
                    message=(
                        f"{res.name}: latency rose {pct:.1f}% "
                        f"({prev.latency_ms:.1f} ms -> {cur_lat:.1f} ms)"
                    ),
                )
            )
    return regressions
