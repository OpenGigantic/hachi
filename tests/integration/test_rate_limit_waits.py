"""BB-786 to BB-788, and BB-809: how long a turn waits for a busy provider."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator

import anthropic
import httpx
import pytest

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import AnthropicClient, BaseLLMClient, OpenAICompatibleClient
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy
from hachi.gateway.errors import explain_failed_call
from tests.integration.model_server import ModelServer

_OVERLOADED = '{"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}'
_LIMITED = '{"error": {"message": "Rate limit exceeded", "code": "rate_limit_exceeded"}}'
_NO_CREDIT = '{"error": {"message": "No credit left", "code": "insufficient_quota"}}'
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


@pytest.mark.parametrize("build", [_claude, _openai])
@pytest.mark.parametrize(("asked", "tries"), [("1", 3), ("20", 3), ("86400", 1)])
def test_no_wait_helps_an_account_without_credit(
    servers: list[ModelServer],
    slept: list[float],
    build: Callable[[ModelServer], BaseLLMClient],
    asked: str,
    tries: int,
) -> None:
    """BB-810: it was tried 9 times, like an overloaded server."""
    _refuse(servers[0], 429, _NO_CREDIT, retry_after=asked)

    with pytest.raises((anthropic.APIStatusError, httpx.HTTPStatusError)):
        _loop(build(servers[0])).run()

    assert len(servers[0].requests) == tries
    assert sum(slept) < 1


def test_a_long_limit_of_the_second_model_does_not_end_the_wait_for_the_first(
    servers: list[ModelServer],
) -> None:
    """BB-811: an overloaded server is often back much sooner than it says."""
    first, second = servers
    _refuse(first, 529, _OVERLOADED, retry_after="120")
    _recover(first, 0.2)
    _refuse(second, 429, _LIMITED, retry_after="90")

    assert _loop(_chain(_claude(first), _openai(second))).run() == "Noted."


@pytest.mark.parametrize("status", [500, 502, 504])
def test_a_bad_key_of_the_second_model_does_not_hide_a_short_failure(
    servers: list[ModelServer], status: int
) -> None:
    """BB-811: the turn ended with the 401 of the second model."""
    first, second = servers
    failure = status, {}, _OVERLOADED
    first.scripted = lambda request: failure if len(first.requests) == 1 else None
    _refuse(second, 401, _BAD_KEY)

    assert _loop(_chain(_openai(first), _openai(second))).run() == "Noted."


@pytest.mark.parametrize("status", [500, 502, 503, 504])
@pytest.mark.parametrize("is_limited_first", [True, False])
def test_a_long_limit_of_one_model_does_not_hide_a_short_failure_of_the_other(
    servers: list[ModelServer], is_limited_first: bool, status: int
) -> None:
    """BB-822: the turn ended with the limit, after one call to each model."""
    limited, unwell = servers if is_limited_first else reversed(servers)
    _refuse(limited, 429, _LIMITED, retry_after="3600")
    failure = status, {}, _OVERLOADED
    unwell.scripted = lambda request: failure if len(unwell.requests) == 1 else None

    assert _loop(_chain(*map(_openai, servers))).run() in {unwell.answer, unwell.title}
    assert len(unwell.requests) == 2


@pytest.mark.parametrize("is_limited_first", [True, False])
def test_a_model_without_credit_does_not_hide_a_long_limit(
    servers: list[ModelServer], is_limited_first: bool
) -> None:
    """BB-843: the turn asked both models three times, and never named the limit."""
    limited, empty = servers if is_limited_first else reversed(servers)
    _refuse(limited, 429, _LIMITED, retry_after="3600")
    _refuse(empty, 429, _NO_CREDIT)

    with pytest.raises(httpx.HTTPStatusError) as failure:
        _loop(_chain(*map(_openai, servers))).run()

    assert "Rate limit exceeded" in failure.value.response.text
    assert [len(server.requests) for server in servers] == [1, 1]


def test_a_wait_that_cannot_fit_names_the_limit(servers: list[ModelServer]) -> None:
    """BB-788: the turn waited its last seconds, and said only that its time was up."""
    _refuse(servers[0], 429, _LIMITED, retry_after="30")
    started = time.monotonic()

    with pytest.raises(httpx.HTTPStatusError, match="429"):
        _loop(_openai(servers[0]), wall_seconds=5).run()
    assert time.monotonic() - started < 3


def _event(name: str, **data: object) -> str:
    return f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n"


def _fail_in_the_stream(server: ModelServer, kind: str, *, after: str = "") -> None:
    """Open an answer of Claude, and then send an error of this *kind*, *after* some text."""
    usage = {"input_tokens": 1, "output_tokens": 1}
    message = {"id": "m", "type": "message", "role": "assistant", "content": [], "usage": usage}
    text = {"type": "text_delta", "text": after}
    started = _event("message_start", message=message) + _event("ping")
    block = _event("content_block_start", index=0, content_block={"type": "text", "text": ""})
    said = block + _event("content_block_delta", index=0, delta=text) if after else ""
    error = _event("error", error={"type": kind, "message": "Not now"})
    server.raw = (200, {"Content-Type": "text/event-stream"}, started + said + error)


@pytest.mark.parametrize(
    ("kind", "status", "tries"),
    [("overloaded_error", 529, 9), ("api_error", 500, 9), ("rate_limit_error", 429, 4)],
)
def test_an_error_in_the_stream_of_claude_is_repeated_like_its_status(
    servers: list[ModelServer], slept: list[float], kind: str, status: int, tries: int
) -> None:
    """BB-809: the stream had opened with the status 200, and the turn ended at once."""
    body = json.dumps({"type": "error", "error": {"type": kind, "message": "Not now"}})
    _fail_in_the_stream(servers[0], kind)
    _refuse(servers[1], status, body)

    for server in servers:
        with pytest.raises(anthropic.APIStatusError) as failure:
            _loop(_claude(server)).run()
        assert failure.value.status_code == status
        assert "Not now" in explain_failed_call(failure.value)

    assert [len(server.requests) for server in servers] == [tries, tries]


def test_an_overload_in_the_stream_of_claude_is_outlasted(servers: list[ModelServer]) -> None:
    _fail_in_the_stream(servers[0], "overloaded_error")
    _recover(servers[0], 0.3)

    assert _loop(_claude(servers[0])).run() == "Noted."


def test_nothing_is_repeated_after_text_has_arrived(servers: list[ModelServer]) -> None:
    _fail_in_the_stream(servers[0], "overloaded_error", after="It is")

    assert _loop(_claude(servers[0])).run().count("It is") == 1
    assert len(servers[0].requests) == 1
