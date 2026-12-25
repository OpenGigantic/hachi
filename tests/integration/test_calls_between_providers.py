"""What a provider's error says, and what the next provider gets when one fails."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

import pytest

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import AnthropicClient, OpenAICompatibleClient
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy
from tests.integration.gateway_restarts import run_gateway
from tests.integration.model_server import ModelServer, configure

CAUSE = "Function id 'x': DEGRADED function cannot be invoked"
# A router such as OpenRouter puts what the provider behind it said into a text.
ROUTED = {
    "error": {
        "message": "Provider returned error",
        "code": 400,
        "metadata": {
            "raw": json.dumps({"status": 400, "title": "Bad Request", "detail": CAUSE}),
            "provider_name": "Nvidia",
        },
    }
}


def _with_fallback(first: ModelServer, second: ModelServer) -> ResilientClient:
    policy = RetryPolicy(max_attempts=1)
    clients = (
        OpenAICompatibleClient(f"{first.url}/v1", "first", "key"),
        AnthropicClient("key", "claude-haiku-5-5", base_url=second.url),
    )
    recorders = [HealthRecorder(name, policy) for name in ("first", "second")]
    return ResilientClient(clients[0], policy, recorders[0], [(clients[1], recorders[1])])


@pytest.mark.usefixtures("decoy")
def test_the_chat_and_the_log_name_the_cause_behind_a_router(
    chosen: ModelServer, caplog: pytest.LogCaptureFixture
) -> None:
    configure(chosen, "openai-compatible", "own-model")
    chosen.raw = (400, {"Content-Type": "application/json"}, json.dumps(ROUTED))
    with run_gateway() as gateway, caplog.at_level(logging.WARNING):
        answer = gateway.post(gateway.open_session(), "Hello").json()

    assert f"Provider returned error (Nvidia): {CAUSE}" in answer["message"]
    [error] = [r.getMessage() for r in caplog.records if "Model error" in r.getMessage()]
    assert CAUSE in error
    assert "status 400" in error


def test_the_log_says_why_a_provider_failed_when_another_one_answers(
    start_server: Callable[[], ModelServer], caplog: pytest.LogCaptureFixture
) -> None:
    first, second = start_server(), start_server()
    secret = "-".join(("sk", "proj", "abcdefghijklmnopqrstuvwxyz123456"))
    reason = f"{'x' * 285} {secret}"
    first.raw = (502, {}, json.dumps({"error": {"message": reason}}))
    loop = ExecutionLoop(_with_fallback(first, second), ToolRegistry(), SubAgentMemory())
    loop.add_user_message("Hello")

    with caplog.at_level(logging.WARNING):
        assert loop.run() == second.answer

    [line] = [r.getMessage() for r in caplog.records if "answered with status" in r.getMessage()]
    assert line.startswith(f"{first.url} answered with status 502: xxx")
    assert secret[:12] not in line
