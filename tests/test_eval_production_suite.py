"""Tests for eval replay trajectory capture and trajectory assertions."""

from __future__ import annotations

from typing import Any

from hachi.core.eval import (
    ToolCallRecord,
    TurnTrajectory,
    max_latency_ms,
    tool_arg_contains,
    tool_not_called,
)
from hachi.core.eval.replay import ReplayCase, ToolSpec, run_replay_suite
from hachi.core.eval.runner import EvalCase, no_error, tool_called
from hachi.core.llm import LLMResponse, TokenUsage, ToolCall


def test_new_assertions_pass_and_fail() -> None:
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


def _echo(**kwargs: Any) -> str:
    """Return the query that the scripted tool call passed."""
    return f"echo {kwargs.get('query', '')}"


def test_replay_captures_tool_arguments_latency_tokens_and_cost() -> None:
    """Replay through ExecutionLoop records tool arguments, latency, tokens, and cost."""
    case = ReplayCase(
        case=EvalCase(
            name="tool_with_usage",
            user_input="Say hello with the echo tool",
            assertions=[no_error(), tool_called("echo_tool")],
        ),
        llm_script=[
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="call-1", name="echo_tool", input={"query": "hello"})],
                usage=TokenUsage(input_tokens=120, output_tokens=20),
                model="claude-haiku-5-5",
                stop_reason="tool_use",
            ),
            LLMResponse(
                content="done",
                usage=TokenUsage(input_tokens=150, output_tokens=10),
                model="claude-haiku-5-5",
                stop_reason="end_turn",
            ),
        ],
        tools=[ToolSpec(name="echo_tool", callable=_echo, description="Echo a query.")],
    )

    (result,) = run_replay_suite([case])

    assert result.passed, result.failures
    trajectory = result.trajectory
    assert trajectory.latency_ms >= 0.0
    assert trajectory.input_tokens > 0
    assert trajectory.output_tokens > 0
    assert trajectory.cost_usd > 0.0
    assert [event.name for event in trajectory.tool_events] == ["echo_tool"]
    assert trajectory.tool_events[0].arguments == {"query": "hello"}
