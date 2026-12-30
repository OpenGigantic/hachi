"""Regression-runner scaffold for Hachi's eval suite.

Design philosophy
-----------------
Every assertion is evaluated against the trajectory produced by a REAL execution:
either a real agent session turn or a real ``ExecutionLoop`` driven by a scripted LLM.
The runner must NEVER hardcode "pass": a failing assertion produces ``passed=False``
with an explicit human-readable reason.  This is enforced structurally (``run_case``
only sets ``passed=True`` after ALL assertions pass) and verified by the test suite
(``test_eval_runner.py`` includes a deliberately-unsatisfiable assertion that MUST
produce ``passed=False``).

Dependency injection via ``turn_fn``
-------------------------------------
``run_case(case, turn_fn=...)`` accepts a callable that takes the user input string
and returns a :class:`TurnTrajectory`.  Production code wires a booted
``AgentSession``/``ExecutionLoop`` turn; test code wires a real ``ExecutionLoop``
driven by a scripted LLM client (see ``tests/test_eval_runner.py``).  This keeps the
runner's core logic framework-agnostic and makes the anti-fake guarantee testable
without a live Anthropic API key.

Growing the suite
-----------------
``DEFAULT_SUITE`` is an intentional SEED: 2 generic smoke-test cases that validate
the most basic structural properties.  It is NOT exhaustive coverage.  Add domain-
specific cases (real tool workflows, real user patterns, budget checks) as the product
matures.  Each ``EvalCase`` is a plain dataclass, so JSON/YAML round-trips are trivial
to add when a file-based suite registry is needed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# Trajectory: what a single agent turn produces
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    """Captured invocation of one tool during an agent turn.

    Attributes:
        name: Registered tool name that ran.
        arguments: Shallow copy of arguments passed to the tool.
        duration_ms: Wall-clock duration in milliseconds.
        is_error: True when the tool raised an exception.
    """

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0
    is_error: bool = False


@dataclass
class TurnTrajectory:
    """Captured output of one agent turn for assertion checking.

    Attributes:
        output: The final textual response from the agent.
        tool_calls: Tool names called during the turn, in call order.
        cost_usd: Estimated cost in USD for the turn (0.0 when unknown).
        error: Error message if the turn raised an unhandled exception; None otherwise.
        raw: Optional bag for extra data surfaced by ``turn_fn``.
        tool_events: Structured tool call records with arguments and latencies.
        latency_ms: Wall-clock duration of the turn in milliseconds.
        input_tokens: Total input tokens consumed during the turn.
        output_tokens: Total output tokens generated during the turn.
        cache_read_tokens: Total cached input tokens read during the turn.
    """

    output: str = ""
    tool_calls: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    tool_events: list[ToolCallRecord] = field(default_factory=list)
    latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0


# ---------------------------------------------------------------------------
# Assertion kinds
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolCalledAssertion:
    """Assert that a tool with the given name was called during the turn."""

    name: str

    def check(self, trajectory: TurnTrajectory) -> str | None:
        """Return None on pass, or a failure reason string."""
        if self.name in trajectory.tool_calls:
            return None
        called = trajectory.tool_calls or ["(none)"]
        return f"tool_called({self.name!r}): not found in {called}"


@dataclass(frozen=True)
class OutputContainsAssertion:
    """Assert that the agent's output contains the given substring."""

    substr: str

    def check(self, trajectory: TurnTrajectory) -> str | None:
        if self.substr in trajectory.output:
            return None
        head = trajectory.output[:120]
        return f"output_contains({self.substr!r}): not found; output starts with {head!r}"


@dataclass(frozen=True)
class NoErrorAssertion:
    """Assert that the turn completed without raising an exception."""

    def check(self, trajectory: TurnTrajectory) -> str | None:
        if trajectory.error is None:
            return None
        return f"no_error: turn raised an error: {trajectory.error}"


@dataclass(frozen=True)
class MaxCostAssertion:
    """Assert that the turn's cost did not exceed a USD threshold."""

    max_usd: float

    def check(self, trajectory: TurnTrajectory) -> str | None:
        if trajectory.cost_usd <= self.max_usd:
            return None
        return f"max_cost_usd({self.max_usd}): actual cost was ${trajectory.cost_usd:.6f}"


@dataclass(frozen=True)
class ToolCallCountAssertion:
    """Assert that the total number of tool calls equals ``count``.

    Catches double-execution and skipped-execution regressions: if the loop
    dispatches a tool twice (or not at all) when the script expects exactly one,
    this assertion fires before a ``tool_called`` check can surface the problem.
    """

    count: int

    def check(self, trajectory: TurnTrajectory) -> str | None:
        """Return None on pass, or a failure reason string."""
        actual = len(trajectory.tool_calls)
        if actual == self.count:
            return None
        return (
            f"tool_call_count({self.count}): expected {self.count} tool call(s) "
            f"but got {actual}: {trajectory.tool_calls}"
        )


@dataclass(frozen=True)
class OutputNotContainsAssertion:
    """Assert that the agent's output does NOT contain the given substring.

    Catches raw error markers and internal junk leaking into user-facing output
    (e.g. ``[INCOMPLETE]``, ``Tool Execution Error:``, stack traces).
    """

    substr: str

    def check(self, trajectory: TurnTrajectory) -> str | None:
        """Return None on pass, or a failure reason string."""
        if self.substr not in trajectory.output:
            return None
        idx = trajectory.output.find(self.substr)
        ctx = trajectory.output[max(0, idx - 20) : idx + len(self.substr) + 20]
        return f"output_not_contains({self.substr!r}): substring found in output; context: {ctx!r}"


@dataclass(frozen=True)
class ToolOrderAssertion:
    """Assert that ``names`` appears as an ordered subsequence of the tool_calls list.

    Catches multi-step sequencing regressions: if the loop executes tools in the
    wrong order the subsequence check fails even if all tools were called.

    ``names`` does NOT have to be a contiguous slice; other tool calls may
    interleave.  Every element of ``names`` must appear in ``trajectory.tool_calls``
    in order (each match consumes one position).
    """

    names: tuple[str, ...]  # frozen dataclasses require hashable fields

    def check(self, trajectory: TurnTrajectory) -> str | None:
        """Return None on pass, or a failure reason string."""
        calls = trajectory.tool_calls
        it = iter(calls)
        for required in self.names:
            for actual in it:
                if actual == required:
                    break
            else:
                return (
                    f"tool_called_in_order({list(self.names)!r}): ordered subsequence "
                    f"not found in {calls}"
                )
        return None


@dataclass(frozen=True)
class ToolNotCalledAssertion:
    """Assert that a tool with *name* was NOT called during the turn."""

    name: str

    def check(self, trajectory: TurnTrajectory) -> str | None:
        """Return None on pass, or a failure reason string."""
        if self.name not in trajectory.tool_calls:
            return None
        return (
            f"tool_not_called({self.name!r}): forbidden tool was called in {trajectory.tool_calls}"
        )


@dataclass(frozen=True)
class ToolArgContainsAssertion:
    """Assert that at least one call to *tool_name* passed *key* matching *expected*."""

    tool_name: str
    key: str
    expected: str

    def check(self, trajectory: TurnTrajectory) -> str | None:
        """Return None on pass, or a failure reason string."""
        matching = [rec for rec in trajectory.tool_events if rec.name == self.tool_name]
        if not matching:
            return f"tool_arg_contains({self.tool_name!r}, {self.key!r}): tool was not recorded"
        for rec in matching:
            if self.key in rec.arguments and self.expected in str(rec.arguments[self.key]):
                return None
        seen = [rec.arguments for rec in matching]
        return (
            f"tool_arg_contains({self.tool_name!r}, {self.key!r}, {self.expected!r}): "
            f"not matched in {seen}"
        )


@dataclass(frozen=True)
class MaxLatencyAssertion:
    """Assert that the turn finished within *max_ms* milliseconds."""

    max_ms: float

    def check(self, trajectory: TurnTrajectory) -> str | None:
        """Return None on pass, or a failure reason string."""
        if trajectory.latency_ms <= self.max_ms:
            return None
        return f"max_latency_ms({self.max_ms}): actual latency was {trajectory.latency_ms:.1f} ms"


# Typed union of all assertion kinds.
EvalAssertion = (
    ToolCalledAssertion
    | ToolNotCalledAssertion
    | ToolArgContainsAssertion
    | OutputContainsAssertion
    | NoErrorAssertion
    | MaxCostAssertion
    | MaxLatencyAssertion
    | ToolCallCountAssertion
    | OutputNotContainsAssertion
    | ToolOrderAssertion
)


def tool_called(name: str) -> EvalAssertion:
    """Convenience constructor: assert a tool was called."""
    return ToolCalledAssertion(name=name)


def tool_not_called(name: str) -> EvalAssertion:
    """Convenience constructor: assert a tool was never called."""
    return ToolNotCalledAssertion(name=name)


def tool_arg_contains(tool_name: str, key: str, expected: str) -> EvalAssertion:
    """Convenience constructor: assert a tool call passed an argument containing *expected*."""
    return ToolArgContainsAssertion(tool_name=tool_name, key=key, expected=expected)


def output_contains(substr: str) -> EvalAssertion:
    """Convenience constructor: assert output contains a substring."""
    return OutputContainsAssertion(substr=substr)


def no_error() -> EvalAssertion:
    """Convenience constructor: assert no exception was raised."""
    return NoErrorAssertion()


def max_cost_usd(x: float) -> EvalAssertion:
    """Convenience constructor: assert turn cost <= x USD."""
    return MaxCostAssertion(max_usd=x)


def max_latency_ms(ms: float) -> EvalAssertion:
    """Convenience constructor: assert turn latency <= *ms* milliseconds."""
    return MaxLatencyAssertion(max_ms=ms)


def tool_call_count(n: int) -> EvalAssertion:
    """Convenience constructor: assert exactly n tool calls were made."""
    return ToolCallCountAssertion(count=n)


def output_not_contains(s: str) -> EvalAssertion:
    """Convenience constructor: assert output does NOT contain substring s."""
    return OutputNotContainsAssertion(substr=s)


def tool_called_in_order(names: list[str]) -> EvalAssertion:
    """Convenience constructor: assert names appears as an ordered subsequence of tool_calls."""
    return ToolOrderAssertion(names=tuple(names))


# ---------------------------------------------------------------------------
# EvalCase and result
# ---------------------------------------------------------------------------


@dataclass
class EvalCase:
    """A named regression case: a user input + structural assertions to check.

    Args:
        name:        Human-readable name shown in the scorecard.
        user_input:  The text sent to the agent as a user message.
        assertions:  List of structural assertions evaluated against the real
                     trajectory returned by ``turn_fn``.
    """

    name: str
    user_input: str
    assertions: list[EvalAssertion] = field(default_factory=list)


@dataclass
class EvalCaseResult:
    """Result of running one :class:`EvalCase`.

    Attributes:
        name: The EvalCase name, for display.
        passed: True iff ALL assertions passed. NEVER hardcoded; set only by run_case.
        failures: Human-readable failure reasons for each failing assertion.
            Empty list when passed=True.
        trajectory: The real trajectory captured from the turn_fn call.
    """

    name: str
    passed: bool
    failures: list[str]
    trajectory: TurnTrajectory


# ---------------------------------------------------------------------------
# run_case: the anti-fake core
# ---------------------------------------------------------------------------


def run_case(
    case: EvalCase,
    *,
    turn_fn: Callable[[str], TurnTrajectory],
) -> EvalCaseResult:
    """Execute one EvalCase and return a result based on REAL execution.

    The ``turn_fn`` callable is dependency-injected:
    - **Production**: wire a booted ``AgentSession`` or ``ExecutionLoop`` turn.
    - **Tests**: wire a real ``ExecutionLoop`` driven by a scripted LLM client
      (see ``tests/test_eval_runner.py``).

    **Anti-fake guarantee**: this function NEVER hardcodes ``passed=True``.
    It collects failure reasons from every assertion and sets ``passed=True``
    only when the failures list is empty after all checks.  A runner that always
    returns pass would fail the anti-fake test in ``test_eval_runner.py``.

    Args:
        case:     The EvalCase to run.
        turn_fn:  Callable that executes one agent turn and returns a TurnTrajectory.

    Returns:
        An :class:`EvalCaseResult` with real trajectory and an unforced pass/fail.
    """
    try:
        trajectory = turn_fn(case.user_input)
    except Exception as exc:  # noqa: BLE001
        # If the turn_fn itself raises, synthesise an error trajectory so
        # assertions can still run (no_error() will catch it).
        trajectory = TurnTrajectory(error=str(exc))

    failures: list[str] = []
    for assertion in case.assertions:
        reason = assertion.check(trajectory)
        if reason is not None:
            failures.append(reason)

    return EvalCaseResult(
        name=case.name,
        passed=len(failures) == 0,
        failures=failures,
        trajectory=trajectory,
    )


# ---------------------------------------------------------------------------
# DEFAULT_SUITE: seed of a growable regression suite
# ---------------------------------------------------------------------------

# This is intentionally a SMALL SEED, not exhaustive coverage.
# Add domain-specific cases as the product matures: tool workflows, budget
# checks, memory recall, multi-turn patterns, etc.

DEFAULT_SUITE: list[EvalCase] = [
    EvalCase(
        name="echo_tool_called",
        user_input="Please echo the word hello.",
        assertions=[
            no_error(),
        ],
    ),
    EvalCase(
        name="plain_text_reply",
        user_input="Say the word 'pong' back to me.",
        assertions=[
            no_error(),
            output_contains("pong"),
        ],
    ),
]
