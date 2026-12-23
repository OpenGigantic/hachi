"""What a fallback model costs counts under its own name and price."""

from __future__ import annotations

import socket

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import CostTracker, OpenAICompatibleClient
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy
from tests.integration.model_server import ModelServer


def _closed_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port: int = server.getsockname()[1]
    return port


def test_the_model_that_answered_is_the_one_that_is_paid(chosen: ModelServer) -> None:
    """BB-554: the first model's price was used, so a cap could come too late."""
    policy = RetryPolicy(max_attempts=1)
    dead = OpenAICompatibleClient(f"http://127.0.0.1:{_closed_port()}/v1", "gpt-6-luna")
    alive = OpenAICompatibleClient(f"{chosen.url}/v1", "claude-opus-5-6")
    client = ResilientClient(
        dead, policy, HealthRecorder("a", policy), [(alive, HealthRecorder("b", policy))]
    )
    tracker = CostTracker()
    loop = ExecutionLoop(client, ToolRegistry(), SubAgentMemory(), cost_tracker=tracker)
    loop.add_user_message("Hello")

    assert loop.run() == chosen.title
    loop.shutdown()

    assert list(tracker.per_model_snapshot()) == ["claude-opus-5-6"]
