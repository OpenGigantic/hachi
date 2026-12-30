"""Regression tests for context overflow recovery, Retry-After, and token budget checks."""

from __future__ import annotations

import types
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from hachi.core.agent import ExecutionLoop, ToolRegistry
from hachi.core.errors import ConfigError
from hachi.core.llm import LLMResponse, Message
from hachi.core.memory import MemoryManager
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy, resilient_call

if TYPE_CHECKING:
    from collections.abc import Generator


class _StatusError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response: object | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code
        self.response = response or types.SimpleNamespace(
            status_code=status_code,
            headers=headers or {},
            text="",
        )


def _openai_overflow_error() -> httpx.HTTPStatusError:
    """Return the status error an OpenAI-compatible server raises for a long prompt."""
    request = httpx.Request("POST", "https://example.test/v1/chat/completions")
    response = httpx.Response(
        400,
        json={
            "error": {
                "message": (
                    "This model's maximum context length is 128000 tokens. "
                    "However, your messages resulted in 140000 tokens. "
                    "Please reduce the length of the messages."
                ),
                "type": "invalid_request_error",
                "param": "messages",
                "code": "context_length_exceeded",
            }
        },
        request=request,
    )
    return httpx.HTTPStatusError(
        "Client error '400 Bad Request' for url 'https://example.test/v1/chat/completions'",
        request=request,
        response=response,
    )


def test_execution_loop_recovers_from_openai_context_overflow_by_compacting_once() -> None:
    """OpenAI-compatible HTTP 400 prompt-too-long triggers compaction and a single retry."""
    mm = MemoryManager(max_active_messages=50, max_active_tokens=200_000)
    for idx in range(10):
        role = "user" if idx % 2 == 0 else "assistant"
        mm.add_message(Message(role=role, content=f"turn {idx} " + ("x" * 1200)))
    mm.add_message(Message(role="user", content="final question"))
    initial_len = len(mm.history)

    class _OverflowOnceLLM:
        model = "gpt-4o"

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
                raise _openai_overflow_error()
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


def test_overflow_compaction_keeps_running_request_and_leaves_client_history_alone() -> None:
    """BB-466: compaction keeps the running request; client-owned histories stay whole."""
    memory = MemoryManager(max_active_messages=50, max_active_tokens=200_000)
    memory.add_message(Message(role="user", content="earlier"))
    memory.add_message(Message(role="assistant", content="earlier reply"))
    request = Message(role="user", content="finish the running task")
    memory.add_message(request)
    for idx in range(8):
        memory.add_message(Message(role="assistant", content=f"step {idx} " + ("x" * 600)))
        memory.add_message(
            Message(
                role="user",
                content=[
                    {
                        "type": "tool_result",
                        "tool_use_id": f"call-{idx}",
                        "content": f"result {idx}",
                    }
                ],
            )
        )

    assert memory.force_compact_for_overflow() is True
    assert any(message is request for message in memory.history)

    client_memory = MemoryManager(max_active_messages=50, max_active_tokens=200_000)
    client_messages = [Message(role="user", content=f"client {idx}") for idx in range(8)]
    client_memory.hold_conversation(client_messages)
    before = client_memory.history
    assert client_memory.force_compact_for_overflow() is False
    assert client_memory.history == before


@pytest.mark.parametrize("value", ["24k", "1.5", "-5", "lots"])
def test_memory_manager_rejects_unusable_max_active_tokens_with_clear_error(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """#954: a bad HACHI_MAX_ACTIVE_TOKENS names the variable and value, not a ValueError."""
    monkeypatch.setenv("HACHI_MAX_ACTIVE_TOKENS", value)

    with pytest.raises(ConfigError) as caught:
        MemoryManager()

    assert not isinstance(caught.value, ValueError)
    assert "HACHI_MAX_ACTIVE_TOKENS" in str(caught.value)
    assert value in str(caught.value)


def test_resilient_call_honors_retry_after_header(monkeypatch: pytest.MonkeyPatch) -> None:
    """resilient_call waits the Retry-After duration from a response status error."""
    sleeps: list[float] = []
    monkeypatch.setattr("hachi.core.resilience.pause", sleeps.append)

    attempts = 0

    def _flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _StatusError(
                "slow down",
                status_code=429,
                response=types.SimpleNamespace(
                    status_code=429,
                    headers={"Retry-After": "4"},
                    text="",
                ),
            )
        return "ok"

    policy = RetryPolicy(max_attempts=2, backoff_base_s=0.1)
    assert resilient_call(_flaky, policy, HealthRecorder("openai", policy)) == "ok"
    assert sleeps == [pytest.approx(4.0)]


def test_execution_loop_retry_event_reports_wait_and_rate_limit_from_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#970: llm.retry includes wait_seconds and rate_limited for a response status error."""
    monkeypatch.setattr("hachi.core.agent._loop.pause", lambda _seconds: None)
    events: list[dict[str, Any]] = []

    class _RetryOnceLLM:
        model = "gpt-4o"

        def __init__(self) -> None:
            self.calls = 0

        def generate(self, **kw: Any) -> LLMResponse:
            return LLMResponse(content="ok")

        def generate_stream(self, **kw: Any) -> Generator[str, None, LLMResponse]:
            self.calls += 1
            if self.calls == 1:
                raise _StatusError(
                    "too many requests",
                    response=types.SimpleNamespace(
                        status_code=429,
                        headers={},
                        text="",
                    ),
                )
            yield "ok"
            return LLMResponse(content="ok")

    loop = ExecutionLoop(
        _RetryOnceLLM(),  # type: ignore[arg-type]
        ToolRegistry(),
        MemoryManager(max_active_messages=50),
        base_system_prompt="sys",
        on_event=lambda et, data: events.append(data) if et == "llm.retry" else None,
    )
    loop.add_user_message("hi")

    assert loop.run(max_iterations=2) == "ok"
    assert events == [
        {
            "attempt": 1,
            "error": "too many requests",
            "wait_seconds": pytest.approx(5.0),
            "rate_limited": True,
        }
    ]


def test_resilient_client_stream_retry_is_owned_by_execution_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ExecutionLoop retries a ResilientClient stream without a hidden inner retry loop."""
    monkeypatch.setattr("hachi.core.agent._loop.pause", lambda _seconds: None)
    events: list[dict[str, Any]] = []

    class _Inner:
        model = "gpt-4o"

        def __init__(self) -> None:
            self.calls = 0

        def generate(self, **kw: Any) -> LLMResponse:
            return LLMResponse(content="ok")

        def generate_stream(self, **kw: Any) -> Generator[str, None, LLMResponse]:
            self.calls += 1
            if self.calls == 1:
                raise _StatusError(
                    "too many requests",
                    response=types.SimpleNamespace(
                        status_code=429,
                        headers={"Retry-After": "0"},
                        text="",
                    ),
                )
            yield "ok"
            return LLMResponse(content="ok")

    inner = _Inner()
    policy = RetryPolicy(max_attempts=1, backoff_base_s=0.0, breaker_threshold=10)
    client = ResilientClient(
        inner,  # type: ignore[arg-type]
        policy,
        HealthRecorder("openai", policy),
    )
    loop = ExecutionLoop(
        client,
        ToolRegistry(),
        MemoryManager(max_active_messages=50),
        base_system_prompt="sys",
        on_event=lambda et, data: events.append(data) if et == "llm.retry" else None,
    )
    loop.add_user_message("hi")

    assert loop.run(max_iterations=2) == "ok"
    assert inner.calls == 2
    assert len(events) == 1
    assert events[0]["rate_limited"] is True
    assert events[0]["wait_seconds"] > 0
