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

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.eval.corpus import DEFAULT_REPLAY_SUITE
    from hachi.core.eval.replay import (
        ReplayCase,
        ReplayEvent,
        ReplayModelRequest,
        ReplayTrace,
        ScriptedLLMClient,
        ToolSpec,
        capture_replay_trace,
        compare_replay_traces,
    )
    from hachi.core.eval.report import EvalReport, build_failure_report
    from hachi.core.eval.runner import (
        DEFAULT_SUITE,
        EvalAssertion,
        EvalCase,
        EvalCaseResult,
        TurnTrajectory,
        run_case,
    )

_EXPORTS = {
    "EvalReport": "report",
    "build_failure_report": "report",
    "EvalAssertion": "runner",
    "EvalCase": "runner",
    "EvalCaseResult": "runner",
    "TurnTrajectory": "runner",
    "run_case": "runner",
    "DEFAULT_SUITE": "runner",
    "DEFAULT_REPLAY_SUITE": "corpus",
    "ReplayCase": "replay",
    "ReplayEvent": "replay",
    "ToolSpec": "replay",
    "ReplayModelRequest": "replay",
    "ReplayTrace": "replay",
    "ScriptedLLMClient": "replay",
    "capture_replay_trace": "replay",
    "compare_replay_traces": "replay",
}

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)

__all__ = [
    "EvalReport",
    "build_failure_report",
    "EvalAssertion",
    "EvalCase",
    "EvalCaseResult",
    "TurnTrajectory",
    "run_case",
    "DEFAULT_SUITE",
    "DEFAULT_REPLAY_SUITE",
    "ReplayCase",
    "ReplayEvent",
    "ReplayModelRequest",
    "ReplayTrace",
    "ScriptedLLMClient",
    "ToolSpec",
    "capture_replay_trace",
    "compare_replay_traces",
]
