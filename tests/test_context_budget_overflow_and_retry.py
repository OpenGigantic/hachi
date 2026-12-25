"""Regression tests for Wave 2 PR 5: model-aware context budget, overflow retry, and Retry-After."""

from __future__ import annotations

import types
from typing import TYPE_CHECKING, Any

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import Message
from hachi.core.llm._client import LLMResponse
from hachi.core.memory import MemoryManager
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy, resilient_call

if TYPE_CHECKING:
    from collections.abc import Generator

    import pytest


class _StatusError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response = types.SimpleNamespace(status_code=status_code, headers=headers or {})


def test_memory_manager_derives_budget_from_model_context_window_and_overhead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MemoryManager must derive active token budget from model context_window minus overhead."""
    monkeypatch.delenv("HACHI_MAX_ACTIVE_TOKENS", raising=False)
    mm = MemoryManager()
    assert mm._max_active_tokens == 24_000

    # A large-context model (200k window) gets a larger budget than hardcoded 24k,
    # and subtracting heavy system/tool overhead lowers the available history budget.
    budget_light = mm.configure_for_model(
        "claude-sonnet-4-5",
        system_tokens=1_000,
        tool_tokens=1_000,
    )
    budget_heavy = mm.configure_for_model(
        "claude-sonnet-4-5",
        system_tokens=40_000,
        tool_tokens=20_000,
    )
    assert budget_light > 24_000
    assert budget_heavy < budget_light

    # Explicit constructor override must never be overwritten by model auto-sizing.
    pinned = MemoryManager(max_active_tokens=10_000)
    assert (
        pinned.configure_for_model("claude-sonnet-4-5", system_tokens=500, tool_tokens=500)
        == 10_000
    )


def test_execution_loop_recovers_from_http_400_context_overflow_by_compacting_once() -> None:
    """HTTP 400 context-length overflow triggers emergency compaction and a single retry."""
    mm = MemoryManager(max_active_messages=50, max_active_tokens=200_000)
    for idx in range(10):
        role = "user" if idx % 2 == 0 else "assistant"
        mm.add_message(Message(role=role, content=f"turn {idx} " + ("x" * 1200)))
    mm.add_message(Message(role="user", content="final question"))
    initial_len = len(mm.history)

    class _OverflowOnceLLM:
        model = "claude-sonnet-4-5"

        def __init__(self) -> None:
            self.calls = 0
            self.seen_lengths: list[int] = []

        def generate(self, **kw: Any) -> LLMResponse:
            return LLMResponse(content="ok")

        def generate_stream(self, **kw: Any) -> Generator[str, None, LLMResponse]:
            self.calls += 1
            msgs = kw.get("messages", [])
            self.seen_lengths.append(len(msgs))
            if self.calls == 1:
                raise _StatusError(
                    "prompt is too long: 215000 tokens > 200000 maximum",
                    status_code=400,
                )
            yield "recovered"
            return LLMResponse(content="recovered")

    llm = _OverflowOnceLLM()
    events: list[str] = []
    loop = ExecutionLoop(
        llm,  # type: ignore[arg-type]
        ToolRegistry(),
        mm,
        base_system_prompt="sys",
        on_event=lambda et, _d: events.append(et),
    )
    result = loop.run(max_iterations=3)

    assert result == "recovered"
    assert llm.calls == 2
    assert llm.seen_lengths[1] < initial_len
    assert "compaction" in events


def test_cancel_before_output_removes_orphan_user_turn_from_history() -> None:
    """Cancelling before any assistant output must not leave an orphan user message in history."""
    memory = SubAgentMemory()
    memory.add_message(Message(role="user", content="earlier"))
    memory.add_message(Message(role="assistant", content="earlier reply"))

    class _NeverCalledLLM:
        model = "fake"

        def generate(self, **_kw: Any) -> LLMResponse:
            return LLMResponse(content="unexpected")

        def generate_stream(self, **_kw: Any) -> Generator[str, None, LLMResponse]:
            yield "unexpected"
            return LLMResponse(content="unexpected")

    loop = ExecutionLoop(
        _NeverCalledLLM(),  # type: ignore[arg-type]
        ToolRegistry(),
        memory,
        base_system_prompt="sys",
    )

    def _cancel_on_thinking(event_type: str, _data: dict[str, Any]) -> None:
        if event_type == "thinking":
            loop.cancel()

    loop.on_event = _cancel_on_thinking
    loop.add_user_message("aborted turn")
    result = loop.run(max_iterations=3)

    assert result == "[CANCELLED]"
    assert [m.role for m in memory.history] == ["user", "assistant"]
    assert memory.history[-1].content == "earlier reply"


def test_resilient_client_does_not_double_retry_inside_execution_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ExecutionLoop must not stack its own 3x retry loop on top of ResilientClient."""
    monkeypatch.setattr("time.sleep", lambda _s: None)

    class _Always429Client:
        model = "gpt-4o"

        def __init__(self) -> None:
            self.calls = 0

        def generate(self, **_kw: Any) -> LLMResponse:
            self.calls += 1
            raise _StatusError("rate limited", status_code=429)

        def generate_stream(self, **_kw: Any) -> Generator[str, None, LLMResponse]:
            self.calls += 1
            raise _StatusError("rate limited", status_code=429)
            yield ""  # pragma: no cover

    inner = _Always429Client()
    policy = RetryPolicy(max_attempts=2, backoff_base_s=0.0, breaker_threshold=10)
    resilient = ResilientClient(
        inner=inner,  # type: ignore[arg-type]
        policy=policy,
        recorder=HealthRecorder("openai", policy),
    )

    loop = ExecutionLoop(
        resilient,
        ToolRegistry(),
        SubAgentMemory(),
        base_system_prompt="sys",
    )
    loop.add_user_message("hi")
    try:
        loop.run(max_iterations=1)
    except _StatusError:
        pass

    # Without unification, ExecutionLoop retries 3x around ResilientClient (3-6+ calls).
    # With unification, max_attempts=2 runs exactly 2 attempts total.
    assert inner.calls == 2, f"Expected exactly 2 unified retry attempts, saw {inner.calls}"


def test_resilient_call_honors_retry_after_header(monkeypatch: pytest.MonkeyPatch) -> None:
    """resilient_call must sleep for the server's Retry-After duration when provided."""
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", lambda secs: sleeps.append(float(secs)))

    attempts = 0

    def _flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _StatusError("slow down", status_code=429, headers={"Retry-After": "4"})
        return "ok"

    policy = RetryPolicy(max_attempts=2, backoff_base_s=0.1)
    result = resilient_call(_flaky, policy, HealthRecorder("openai", policy))

    assert result == "ok"
    assert len(sleeps) == 1
    assert sleeps[0] >= 4.0, f"Expected Retry-After >= 4.0s, slept {sleeps[0]:.2f}s"
