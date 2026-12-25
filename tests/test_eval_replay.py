"""Tests for the record/replay eval harness.

Anti-fake contract
------------------
This test file enforces three properties that prevent the replay harness from
ever lying about pass/fail:

1. Real execution: ``run_replay_suite(DEFAULT_REPLAY_SUITE)`` must produce
   trajectories whose content comes from the scripted ``ExecutionLoop``, not
   from hand-crafted stubs.  We check that tool names actually appear in
   ``trajectory.tool_calls`` and that output substrings come from the scripted
   responses.

2. Anti-fake: a ``ReplayCase`` with an unsatisfiable assertion MUST produce
   ``passed=False`` with a non-empty failure reason.  Any harness that always
   returns ``passed=True`` would fail ``test_failing_case_produces_failed_result``.

3. CLI exit codes: ``eval run`` must exit 0 when all cases pass and exit != 0
   when any case fails.  We verify both paths by (a) running against
   ``DEFAULT_REPLAY_SUITE`` directly and (b) injecting a suite containing a
   deliberately-broken case via monkeypatching.
"""

from __future__ import annotations

import json
from dataclasses import replace
from types import ModuleType
from typing import Any  # noqa: UP035 (needed for the Any annotation in test helpers)

import pytest

from hachi.core.agent import (
    ModelResponseAction,
    PythonTurnBoundaries,
    TurnBoundaryLimits,
    TurnDecisionRuntime,
    choose_model_response_action,
    default_turn_decision_runtime,
    resolve_turn_decision_runtime,
)
from hachi.core.errors import TurnDecisionError
from hachi.core.eval import (
    ReplayEvent,
    ReplayModelRequest,
    capture_replay_trace,
    compare_replay_traces,
)
from hachi.core.eval.corpus import DEFAULT_REPLAY_SUITE
from hachi.core.eval.replay import (
    ReplayCase,
    ScriptedLLMClient,
    ToolSpec,
    make_replay_turn_fn,
    run_replay_suite,
)
from hachi.core.eval.runner import (
    EvalCase,
    no_error,
    output_contains,
    tool_called,
)
from hachi.core.llm import LLMResponse, ToolCall

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _simple_replay_case(
    name: str,
    responses: list[LLMResponse],
    assertions: list,
    tools: list[ToolSpec] | None = None,
) -> ReplayCase:
    """Build a minimal ReplayCase for use in tests."""
    return ReplayCase(
        case=EvalCase(name=name, user_input="test input", assertions=assertions),
        llm_script=responses,
        tools=tools or [],
    )


# ---------------------------------------------------------------------------
# ScriptedLLMClient unit tests
# ---------------------------------------------------------------------------


def test_scripted_client_replays_responses() -> None:
    """ScriptedLLMClient returns each response in order."""
    responses = [LLMResponse(content="a"), LLMResponse(content="b")]
    client = ScriptedLLMClient(responses)
    r1 = client.generate()
    r2 = client.generate()
    assert r1.content == "a"
    assert r2.content == "b"
    assert client.calls == 2


def test_scripted_client_repeats_last_when_exhausted() -> None:
    """ScriptedLLMClient repeats the last response once the queue is exhausted."""
    client = ScriptedLLMClient([LLMResponse(content="only")])
    for _ in range(5):
        r = client.generate()
        assert r.content == "only"


def test_scripted_client_requires_nonempty_responses() -> None:
    with pytest.raises(ValueError, match="at least one"):
        ScriptedLLMClient([])


def test_scripted_client_generate_stream_yields_content() -> None:
    """generate_stream() yields the content and returns the LLMResponse."""
    client = ScriptedLLMClient([LLMResponse(content="hello")])
    gen = client.generate_stream()
    chunks = []
    try:
        while True:
            chunks.append(next(gen))
    except StopIteration as si:
        final = si.value
    assert chunks == ["hello"]
    assert final.content == "hello"


# ---------------------------------------------------------------------------
# make_replay_turn_fn drives a REAL ExecutionLoop
# ---------------------------------------------------------------------------


def test_turn_fn_plain_text_reply() -> None:
    """A simple scripted reply comes through as trajectory.output."""
    rc = _simple_replay_case(
        "text_only",
        [LLMResponse(content="hello world")],
        [no_error(), output_contains("hello world")],
    )
    turn_fn = make_replay_turn_fn(rc)
    traj = turn_fn("say hello")
    assert traj.error is None
    assert "hello world" in traj.output


def test_turn_fn_tool_call_fires_and_appears_in_trajectory() -> None:
    """A tool_call in the script causes the tool to run and appear in tool_calls."""
    tool_was_called = []

    def my_tool(**_kw: Any) -> str:
        tool_was_called.append(True)
        return "my_result"

    rc = ReplayCase(
        case=EvalCase(
            name="tool_fires",
            user_input="call my_tool",
            assertions=[no_error(), tool_called("my_tool")],
        ),
        llm_script=[
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="tc1", name="my_tool", input={})],
            ),
            LLMResponse(content="done"),
        ],
        tools=[ToolSpec(name="my_tool", callable=my_tool)],
    )
    turn_fn = make_replay_turn_fn(rc)
    traj = turn_fn("call my_tool")
    assert traj.error is None
    assert "my_tool" in traj.tool_calls
    assert tool_was_called, "tool callable was never invoked"


def test_turn_fn_cost_is_zero() -> None:
    """cost_usd is always 0.0 for scripted/replay runs (no real cost meter)."""
    rc = _simple_replay_case("cost_check", [LLMResponse(content="x")], [no_error()])
    traj = make_replay_turn_fn(rc)("hi")
    assert traj.cost_usd == 0.0


@pytest.mark.parametrize(
    ("content", "stop_reason", "suffix"),
    [
        ("ready", "end_turn", "ready"),
        ("", "end_turn", ""),
        ("", "max_tokens", ""),
        ("", "length", ""),
        ("partial", "max_tokens", "truncated"),
        ("partial", "length", "truncated"),
    ],
)
def test_trace_captures_terminal_reply_and_request(
    content: str, stop_reason: str, suffix: str
) -> None:
    replay = _simple_replay_case(
        "text", [LLMResponse(content=content, stop_reason=stop_reason)], []
    )

    trace = capture_replay_trace(replay)

    assert trace.error is None
    if suffix == "truncated":
        assert trace.output.startswith(content)
        assert "truncated" in trace.output.lower()
    else:
        assert trace.output == suffix
    requests = [step for step in trace.steps if isinstance(step, ReplayModelRequest)]
    assert len(requests) == 1
    assert json.loads(requests[0].messages[0]) == {"role": "user", "content": "test input"}
    assert requests[0].system_prompt == "eval-replay"
    chunks = [
        step for step in trace.steps if isinstance(step, ReplayEvent) and step.name == "text_delta"
    ]
    assert [json.loads(chunk.payload) for chunk in chunks] == (
        [{"text": content}] if content else []
    )


def _record_value(value: str) -> str:
    return f"Recorded: {value}"


def _tool_trace_case(
    value: str = "blue", *, content: str = "", stop_reason: str | None = None
) -> ReplayCase:
    call = ToolCall(id="call-1", name="record_value", input={"value": value})
    return _simple_replay_case(
        "record",
        [
            LLMResponse(content=content, stop_reason=stop_reason, tool_calls=[call]),
            LLMResponse(content="done"),
        ],
        [],
        [ToolSpec(name="record_value", callable=_record_value)],
    )


def test_trace_records_tool_result_paired_to_the_original_call() -> None:
    trace = capture_replay_trace(_tool_trace_case())
    requests = [step for step in trace.steps if isinstance(step, ReplayModelRequest)]
    events = [step for step in trace.steps if isinstance(step, ReplayEvent)]

    assert trace.output == "done"
    assert trace.error is None
    assert [event.name for event in events] == [
        "budget_nudge",
        "thinking",
        "tool_call",
        "tool_result",
        "thinking",
        "text_delta",
    ]
    assert json.loads(events[2].payload) == {"input": {"value": "blue"}, "name": "record_value"}
    assert [json.loads(schema)["name"] for schema in requests[0].tools] == ["record_value"]
    assert len(requests[0].messages) == 1
    user, assistant, result = [json.loads(message) for message in requests[1].messages]
    assert user == {"role": "user", "content": "test input"}
    assert assistant["content"] == [
        {"type": "tool_use", "id": "call-1", "name": "record_value", "input": {"value": "blue"}}
    ]
    assert result["content"] == [
        {"type": "tool_result", "tool_use_id": "call-1", "content": "Recorded: blue"}
    ]


@pytest.mark.parametrize("stop_reason", ["max_tokens", "length"])
def test_trace_continues_with_a_complete_tool_call_at_the_output_limit(stop_reason: str) -> None:
    replay = _tool_trace_case(content="Recording", stop_reason=stop_reason)

    trace = capture_replay_trace(replay)

    assert trace.error is None
    assert trace.output == "done"
    requests = [step for step in trace.steps if isinstance(step, ReplayModelRequest)]
    assert len(requests) == 2
    assistant, result = [json.loads(message) for message in requests[1].messages[-2:]]
    assert assistant["content"] == [
        {"type": "text", "text": "Recording"},
        {"type": "tool_use", "id": "call-1", "name": "record_value", "input": {"value": "blue"}},
    ]
    assert result["content"] == [
        {"type": "tool_result", "tool_use_id": "call-1", "content": "Recorded: blue"}
    ]


def test_trace_comparison_matches_independent_replays() -> None:
    replay = _tool_trace_case()
    assert compare_replay_traces(capture_replay_trace(replay), capture_replay_trace(replay)) == ()


def test_trace_comparison_detects_a_changed_tool_request() -> None:
    reference = capture_replay_trace(_tool_trace_case())
    candidate = capture_replay_trace(_tool_trace_case("green"))
    assert compare_replay_traces(reference, candidate) == ("steps[3]",)


def test_trace_comparison_detects_a_changed_event_order() -> None:
    trace = capture_replay_trace(_tool_trace_case())
    steps = list(trace.steps)
    steps[3], steps[4] = steps[4], steps[3]
    assert compare_replay_traces(trace, replace(trace, steps=tuple(steps))) == ("steps[3]",)


def test_trace_comparison_detects_a_missing_step() -> None:
    trace = capture_replay_trace(_tool_trace_case())
    assert compare_replay_traces(trace, replace(trace, steps=trace.steps[:-1])) == (
        f"steps[{len(trace.steps) - 1}]",
    )


def test_trace_comparison_detects_a_changed_outcome() -> None:
    trace = capture_replay_trace(_tool_trace_case())
    candidate = replace(trace, output="", error="stopped")
    assert compare_replay_traces(trace, candidate) == ("output", "error")


# ---------------------------------------------------------------------------
# run_replay_suite: integration over the full corpus
# ---------------------------------------------------------------------------


def test_default_replay_suite_all_pass() -> None:
    """Every case in DEFAULT_REPLAY_SUITE must pass.

    This is the primary regression gate: a broken corpus case or a broken loop
    produces a failed result, which fails this test.
    """
    results = run_replay_suite(DEFAULT_REPLAY_SUITE)
    assert len(results) == len(DEFAULT_REPLAY_SUITE)
    for r in results:
        assert r.passed is True, f"Case '{r.name}' failed unexpectedly. Failures: {r.failures}"


def test_default_replay_suite_has_minimum_cases() -> None:
    """DEFAULT_REPLAY_SUITE must contain at least 12 meaningful cases.

    This guards against accidental corpus shrinkage: the suite has
    14 cases covering real loop-mechanics invariants.  Any PR that drops
    below 12 cases will fail this test.
    """
    assert len(DEFAULT_REPLAY_SUITE) >= 12, (
        f"Expected at least 12 cases but found {len(DEFAULT_REPLAY_SUITE)}. "
        "Do not remove corpus cases without a deliberate decision."
    )


def test_default_replay_suite_case_names_are_unique() -> None:
    """All case names in DEFAULT_REPLAY_SUITE must be unique.

    Duplicate names make scorecard output ambiguous and can hide failures.
    """
    names = [rc.case.name for rc in DEFAULT_REPLAY_SUITE]
    assert len(names) == len(set(names)), (
        f"Duplicate case names found: {[n for n in names if names.count(n) > 1]}"
    )


def test_default_replay_suite_tool_case_has_tool_in_trajectory() -> None:
    """The 'single_tool_call' corpus case must have the tool in trajectory.tool_calls.

    This proves the trajectory is REAL (from ExecutionLoop execution), not fabricated.
    """
    results = run_replay_suite(DEFAULT_REPLAY_SUITE)
    tool_result = next(r for r in results if r.name == "single_tool_call")
    assert "fetch_summary" in tool_result.trajectory.tool_calls


def test_default_replay_suite_two_tool_case_has_both_tools() -> None:
    """The 'two_tool_trajectory' corpus case must have both tools in the trajectory."""
    results = run_replay_suite(DEFAULT_REPLAY_SUITE)
    two_tool = next(r for r in results if r.name == "two_tool_trajectory")
    assert "step_one" in two_tool.trajectory.tool_calls
    assert "step_two" in two_tool.trajectory.tool_calls


def test_default_replay_suite_output_contains_paris() -> None:
    """The 'output_contains_smoke' corpus case must have 'Paris' in the output."""
    results = run_replay_suite(DEFAULT_REPLAY_SUITE)
    paris = next(r for r in results if r.name == "output_contains_smoke")
    assert "Paris" in paris.trajectory.output


def test_default_replay_suite_traces_match_between_python_and_native_adapter() -> None:
    """Every corpus case produces an identical replay trace through the native adapter."""
    fake_module = ModuleType("hachi_native")

    def _fake_choose(
        *,
        has_text: bool,
        has_tool_calls: bool,
        stop_reason: str | None,
    ) -> str:
        return choose_model_response_action(
            has_text=has_text,
            has_tool_calls=has_tool_calls,
            stop_reason=stop_reason,
        ).value

    class _FakeBoundaryState:
        def __init__(self, **kwargs: Any) -> None:
            self._inner = PythonTurnBoundaries(TurnBoundaryLimits(**kwargs))

        @property
        def iterations(self) -> int:
            return self._inner.iterations

        def begin_iteration(self) -> str:
            return self._inner.begin_iteration().value

        def check_interrupt(self, **kwargs: Any) -> str:
            return self._inner.check_interrupt(**kwargs).value

        def check_pre_model_budget(self, **kwargs: Any) -> str:
            return self._inner.check_pre_model_budget(**kwargs).value

        def check_post_model_budget(self, **kwargs: Any) -> str:
            return self._inner.check_post_model_budget(**kwargs).value

    fake_module.__dict__["choose_model_response_action"] = _fake_choose
    fake_module.__dict__["TurnBoundaryState"] = _FakeBoundaryState

    python_runtime = default_turn_decision_runtime()
    native_runtime = resolve_turn_decision_runtime(
        "native",
        import_module=lambda _name: fake_module,
    )
    assert native_runtime.backend == "native"

    matched = 0
    for replay_case in DEFAULT_REPLAY_SUITE:
        reference = capture_replay_trace(replay_case, decision_runtime=python_runtime)
        candidate = capture_replay_trace(replay_case, decision_runtime=native_runtime)
        assert compare_replay_traces(reference, candidate) == (), replay_case.case.name
        matched += 1

    assert matched >= 14


def test_native_mid_turn_failure_records_error_without_replaying_model_or_running_tools() -> None:
    """A mid-turn TurnDecisionError stops the turn before tool dispatch or a second model call."""
    tool_invoked = False

    def tracked_tool(**_kwargs: Any) -> str:
        nonlocal tool_invoked
        tool_invoked = True
        return "should not run"

    def _failing_chooser(
        *,
        has_text: bool,
        has_tool_calls: bool,
        stop_reason: str | None,
    ) -> ModelResponseAction:
        raise TurnDecisionError("native chooser failed mid-turn")

    replay = _simple_replay_case(
        "native_failure",
        [
            LLMResponse(
                content="calling tool",
                stop_reason="tool_use",
                tool_calls=[ToolCall(id="call-fail-1", name="tracked_tool", input={})],
            )
        ],
        [],
        [ToolSpec(name="tracked_tool", callable=tracked_tool)],
    )
    failing_runtime = TurnDecisionRuntime(backend="native", choose_action=_failing_chooser)

    trace = capture_replay_trace(replay, decision_runtime=failing_runtime)

    assert trace.error is not None
    assert "native chooser failed mid-turn" in trace.error
    requests = [step for step in trace.steps if isinstance(step, ReplayModelRequest)]
    assert len(requests) == 1
    events = [step for step in trace.steps if isinstance(step, ReplayEvent)]
    assert all(event.name not in {"text_chunk", "tool_call", "tool_result"} for event in events)
    assert tool_invoked is False


# ---------------------------------------------------------------------------
# Anti-fake: a failing case MUST produce passed=False
# ---------------------------------------------------------------------------


def test_failing_case_produces_failed_result() -> None:
    """ANTI-FAKE: an unsatisfiable assertion must produce passed=False.

    The scripted LLM returns 'pong', but the assertion checks for
    'NEVER_PRESENT_IN_OUTPUT'.  Any harness that always returns passed=True
    would fail this test.
    """
    rc = _simple_replay_case(
        "anti_fake",
        [LLMResponse(content="pong")],
        [
            no_error(),  # this PASSES
            output_contains("NEVER_PRESENT_IN_OUTPUT"),  # this MUST FAIL
        ],
    )
    results = run_replay_suite([rc])
    assert len(results) == 1
    result = results[0]
    assert result.passed is False, "Anti-fake violated: harness returned passed=True"
    assert len(result.failures) == 1
    assert "NEVER_PRESENT_IN_OUTPUT" in result.failures[0]
    # The real trajectory was still captured (output comes from the scripted loop).
    assert result.trajectory.output == "pong"


def test_missing_tool_assertion_fails_with_reason() -> None:
    """tool_called for an uncalled tool produces passed=False with a useful reason."""
    rc = _simple_replay_case(
        "ghost_tool",
        [LLMResponse(content="I did nothing")],
        [tool_called("ghost_tool")],
    )
    results = run_replay_suite([rc])
    result = results[0]
    assert result.passed is False
    assert "ghost_tool" in result.failures[0]


def test_multiple_failing_assertions_all_reported() -> None:
    """Every failing assertion is collected, including those after the first."""
    rc = _simple_replay_case(
        "multi_fail",
        [LLMResponse(content="something else")],
        [
            output_contains("ABSENT_1"),
            output_contains("ABSENT_2"),
            tool_called("ghost"),
        ],
    )
    results = run_replay_suite([rc])
    result = results[0]
    assert result.passed is False
    assert len(result.failures) == 3


# ---------------------------------------------------------------------------
# CLI exit-code tests
# ---------------------------------------------------------------------------


def _get_cli_app():
    """Return the Typer app from the CLI main entry point."""
    from hachi.cli.main import app

    return app


def test_eval_run_cli_exits_zero_on_all_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """``hachi eval run`` exits 0 when DEFAULT_REPLAY_SUITE all pass."""
    from typer.testing import CliRunner

    app = _get_cli_app()
    runner = CliRunner()
    result = runner.invoke(app, ["eval", "run"])
    # Exit code 0 means all cases passed.
    assert result.exit_code == 0, (
        f"Expected exit code 0 but got {result.exit_code}.\nOutput:\n{result.output}"
    )
    assert "passed" in result.output.lower()


def test_eval_run_cli_exits_nonzero_on_failing_case(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    """``hachi eval run --suite <failing.py>`` exits non-zero when a case fails.

    We write a tiny .py suite file containing a deliberately-broken ReplayCase
    (unsatisfiable output_contains assertion) and pass it via --suite so we
    don't need to monkeypatch the corpus module.
    """
    from typer.testing import CliRunner

    suite_py = tmp_path / "failing_suite.py"
    suite_py.write_text(
        """\
from hachi.core.eval.replay import ReplayCase, ToolSpec
from hachi.core.eval.runner import EvalCase, no_error, output_contains
from hachi.core.llm._client import LLMResponse

SUITE = [
    ReplayCase(
        case=EvalCase(
            name="will_fail",
            user_input="say pong",
            assertions=[
                no_error(),
                output_contains("NEVER_PRESENT"),
            ],
        ),
        llm_script=[LLMResponse(content="pong")],
    ),
]
""",
        encoding="utf-8",
    )

    app = _get_cli_app()
    runner = CliRunner()
    result = runner.invoke(app, ["eval", "run", "--suite", str(suite_py)])

    # The command must exit non-zero when any case fails.
    assert result.exit_code != 0, (
        f"Expected non-zero exit code but got 0.\nOutput:\n{result.output}"
    )
    assert "FAIL" in result.output or "failed" in result.output.lower()


def test_eval_run_cli_suite_option_respects_all_pass_file(tmp_path) -> None:
    """A .py suite file with all-passing cases exits 0."""
    from typer.testing import CliRunner

    suite_py = tmp_path / "passing_suite.py"
    suite_py.write_text(
        """\
from hachi.core.eval.replay import ReplayCase
from hachi.core.eval.runner import EvalCase, no_error, output_contains
from hachi.core.llm._client import LLMResponse

SUITE = [
    ReplayCase(
        case=EvalCase(
            name="passes",
            user_input="say hello",
            assertions=[no_error(), output_contains("hello")],
        ),
        llm_script=[LLMResponse(content="hello there")],
    ),
]
""",
        encoding="utf-8",
    )

    app = _get_cli_app()
    runner = CliRunner()
    result = runner.invoke(app, ["eval", "run", "--suite", str(suite_py)])
    assert result.exit_code == 0, (
        f"Expected exit code 0 but got {result.exit_code}.\nOutput:\n{result.output}"
    )
