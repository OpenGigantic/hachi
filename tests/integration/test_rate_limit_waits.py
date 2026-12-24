"""BB-786 to BB-788: how long a turn waits for a busy provider, and what it says after."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator

import anthropic
import httpx
import pytest

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import AnthropicClient, BaseLLMClient, OpenAICompatibleClient
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy
from tests.integration.model_server import ModelServer

_OVERLOADED = '{"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}'
_LIMITED = '{"error": {"message": "Rate limit exceeded", "code": "rate_limit_exceeded"}}'
_BAD_KEY = '{"error": {"message": "Invalid key"}}'


@pytest.fixture
def servers() -> Iterator[list[ModelServer]]:
    servers = [ModelServer(), ModelServer()]
    threads = [threading.Thread(target=s.serve_forever, args=(0.02,)) for s in servers]
    for thread in threads:
        thread.start()
    yield servers
    for server, thread in zip(servers, threads, strict=True):
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    # A twentieth of the usual waits between the tries.
    monkeypatch.setattr("hachi.core.agent._loop._LLM_RETRY_BASE_DELAY", 0.05)


@pytest.fixture
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Add up the waits of the loop, the fallbacks, and the SDK, instead of sleeping."""
    waits: list[float] = []

    class _Clock:
        def __getattr__(self, name: str) -> object:
            return getattr(time, name)

        def sleep(self, seconds: float) -> None:
            waits.append(seconds)

    monkeypatch.setattr("hachi.core.agent._loop.pause", waits.append)
    monkeypatch.setattr("hachi.core.resilience.pause", waits.append)
    monkeypatch.setattr("anthropic._base_client.time", _Clock())
    return waits


def _refuse(server: ModelServer, status: int, body: str, **headers: str) -> None:
    named = {name.replace("_", "-"): value for name, value in headers.items()}
    server.raw = (status, {"Content-Length": str(len(body)), **named}, body)


def _recover(server: ModelServer, seconds: float) -> None:
    threading.Timer(seconds, setattr, (server, "raw", None)).start()


def _claude(server: ModelServer) -> AnthropicClient:
    return AnthropicClient("k", "claude-haiku-5-5", base_url=server.url)


def _openai(server: ModelServer) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(f"{server.url}/v1", "m", api_key="k")


def _chain(
    first: BaseLLMClient, second: BaseLLMClient, policy: RetryPolicy | None = None
) -> ResilientClient:
    policy = policy or RetryPolicy()
    fallback = (second, HealthRecorder("second", policy))
    return ResilientClient(first, policy, HealthRecorder("first", policy), [fallback])


def _loop(client: BaseLLMClient, wall_seconds: float = 600.0) -> ExecutionLoop:
    loop = ExecutionLoop(client, ToolRegistry(), SubAgentMemory(), max_wall_seconds=wall_seconds)
    loop.add_user_message("Hello")
    return loop


def _stop_soon(loop: ExecutionLoop) -> None:
    started = time.monotonic()
    threading.Timer(0.5, loop.cancel).start()

    assert loop.run() == "[CANCELLED]"
    assert time.monotonic() - started < 5


@pytest.mark.parametrize(("status", "asked"), [(529, "0.05"), (503, "120")])
def test_an_overloaded_claude_server_is_outlasted(
    servers: list[ModelServer], status: int, asked: str
) -> None:
    """BB-786: the turn gave up after 3 tries, or after 1 when more than a minute was asked."""
    _refuse(servers[0], status, _OVERLOADED, retry_after=asked)
    _recover(servers[0], 0.3)

    assert _loop(_claude(servers[0])).run() == "Noted."


@pytest.mark.parametrize("asked", ["0.01", "120"])
def test_an_overloaded_server_gets_as_many_tries_as_before(
    servers: list[ModelServer], asked: str
) -> None:
    _refuse(servers[0], 529, _OVERLOADED, retry_after=asked)

    with pytest.raises(anthropic.APIStatusError):
        _loop(_claude(servers[0])).run()
    assert len(servers[0].requests) == 9


def test_a_server_error_that_names_a_wait_is_repeated(servers: list[ModelServer]) -> None:
    """The SDK repeats every status from 500 up, so the loop does once it takes over the wait."""
    _refuse(servers[0], 520, _OVERLOADED, retry_after="0.05")
    _recover(servers[0], 0.2)

    assert _loop(_claude(servers[0])).run() == "Noted."


def test_a_stop_ends_a_wait_in_milliseconds(servers: list[ModelServer]) -> None:
    _refuse(servers[0], 529, _OVERLOADED, retry_after_ms="30000")

    _stop_soon(_loop(_claude(servers[0])))


@pytest.mark.parametrize(("status", "asked"), [(529, "30"), (529, "7"), (429, "60"), (429, "25")])
def test_the_waits_of_a_call_take_about_a_minute(
    servers: list[ModelServer], slept: list[float], status: int, asked: str
) -> None:
    _refuse(servers[0], status, _OVERLOADED, retry_after=asked)

    with pytest.raises(anthropic.APIStatusError):
        _loop(_claude(servers[0])).run()
    assert int(asked) <= sum(slept) <= 66


def test_two_limited_models_take_no_longer_than_one(
    servers: list[ModelServer], slept: list[float]
) -> None:
    """BB-787: the SDK of the second model waited by itself, again and again."""
    first, second = servers
    _refuse(first, 429, _LIMITED, retry_after="60")
    _refuse(second, 429, _LIMITED, retry_after="60")

    with pytest.raises((anthropic.APIStatusError, httpx.HTTPStatusError)):
        _loop(_chain(_openai(first), _claude(second))).run()
    assert sum(slept) <= 75


def test_a_stop_ends_the_wait_of_a_second_claude_model(servers: list[ModelServer]) -> None:
    first, second = servers
    _refuse(first, 429, _LIMITED, retry_after="20")
    _refuse(second, 429, _LIMITED, retry_after="20")

    _stop_soon(_loop(_chain(_openai(first), _claude(second))))


@pytest.mark.parametrize("second_is", ["not running", "without a key"])
def test_an_unusable_second_model_does_not_end_the_wait(
    servers: list[ModelServer], second_is: str
) -> None:
    first, second = servers
    _refuse(first, 429, _LIMITED)
    _recover(first, 1.5)
    _refuse(second, 401, _BAD_KEY)
    unused = OpenAICompatibleClient("http://127.0.0.1:9/v1", "local", api_key="k")

    fallback = unused if second_is == "not running" else _openai(second)

    # Its breaker opens after one failure, and then its error says nothing about the first.
    policy = RetryPolicy(breaker_threshold=1)

    assert _loop(_chain(_openai(first), fallback, policy)).run() == "Noted."


def test_the_turn_waits_for_a_limited_second_model(servers: list[ModelServer]) -> None:
    """Also while the breaker of the second model keeps it from being asked."""
    first, second = servers
    _refuse(first, 401, _BAD_KEY)
    _refuse(second, 429, _LIMITED)
    _recover(second, 0.2)
    policy = RetryPolicy(breaker_threshold=1, breaker_cooldown_s=0.5)

    # A fallback is asked for its answer in one piece, which this server titles.
    assert _loop(_chain(_openai(first), _openai(second), policy)).run() == second.title


def test_a_wait_that_cannot_fit_names_the_limit(servers: list[ModelServer]) -> None:
    """BB-788: the turn waited its last seconds, and said only that its time was up."""
    _refuse(servers[0], 429, _LIMITED, retry_after="30")
    started = time.monotonic()

    with pytest.raises(httpx.HTTPStatusError, match="429"):
        _loop(_openai(servers[0]), wall_seconds=5).run()
    assert time.monotonic() - started < 3
