"""Eval substrate for Hachi: failure-mining reports and regression-runner scaffold.

Public API
----------
- :class:`EvalReport`: typed dataclass holding aggregated analytics over interaction rows.
- :func:`build_failure_report`: pure function; no I/O; fully testable against seeded rows.
- :class:`EvalCase`: a named regression case with structural assertions.
- :class:`EvalAssertion`: typed union of assertion kinds.
- :class:`EvalCaseResult`: result of running one EvalCase.
- :class:`ToolCallRecord`: one recorded tool call with arguments and duration.
- :class:`TurnTrajectory`: what one turn produced, including tokens, cost, and latency.
- :func:`run_case`: executes one case against a caller-supplied turn function.
- :func:`tool_arg_contains`, :func:`tool_not_called`, :func:`max_latency_ms`: trajectory assertions.
- :data:`DEFAULT_SUITE`: seed suite (1-2 generic cases); intended to grow over time.
"""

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
    "DEFAULT_SUITE",
    "EvalAssertion",
    "EvalCase",
    "EvalCaseResult",
    "EvalReport",
    "ToolCallRecord",
    "TurnTrajectory",
    "build_failure_report",
    "max_latency_ms",
    "run_case",
    "tool_arg_contains",
    "tool_not_called",
]
