"""Eval substrate for Hachi: failure-mining reports and regression-runner scaffold.

Public API
----------
- :class:`EvalReport`: typed dataclass holding aggregated analytics over interaction rows.
- :func:`build_failure_report`: pure function; no I/O; fully testable against seeded rows.
- :class:`EvalCase`: a named regression case with structural assertions.
- :class:`EvalAssertion`: typed union of assertion kinds.
- :class:`EvalCaseResult`: result of running one EvalCase.
- :func:`run_case`: executes one case against a caller-supplied turn function.
- :data:`DEFAULT_SUITE`: seed suite (1-2 generic cases); intended to grow over time.
"""

from hachi.core.eval.adversarial import (
    ADVERSARIAL_REPLAY_SUITE,
    export_failures_to_cases,
    serialize_cases,
)
from hachi.core.eval.baselines import (
    BaselineRegression,
    CaseBaseline,
    compare_to_baseline,
    extract_baselines,
    load_baseline,
    save_baseline,
)
from hachi.core.eval.report import EvalReport, build_failure_report
from hachi.core.eval.runner import (
    DEFAULT_SUITE,
    EvalAssertion,
    EvalCase,
    EvalCaseResult,
    ToolCallRecord,
    TurnTrajectory,
    max_latency_ms,
    run_case,
    tool_arg_contains,
    tool_not_called,
)

__all__ = [
    "ADVERSARIAL_REPLAY_SUITE",
    "BaselineRegression",
    "CaseBaseline",
    "DEFAULT_SUITE",
    "EvalAssertion",
    "EvalCase",
    "EvalCaseResult",
    "EvalReport",
    "ToolCallRecord",
    "TurnTrajectory",
    "build_failure_report",
    "compare_to_baseline",
    "export_failures_to_cases",
    "extract_baselines",
    "load_baseline",
    "max_latency_ms",
    "run_case",
    "save_baseline",
    "serialize_cases",
    "tool_arg_contains",
    "tool_not_called",
]
