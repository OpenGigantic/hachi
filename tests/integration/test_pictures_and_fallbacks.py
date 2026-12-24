"""With several models, each may look at a picture before one answers without it (BB-808)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import AnthropicClient, BaseLLMClient, Message, OpenAICompatibleClient
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy
from tests.integration.model_server import ModelServer, Raw, configure
from tests.integration.test_chat_provider import MAY_READ, Boot, _use_tool, image

__all__ = ["image"]  # A fixture.

_BLIND = "I can't see any picture."
_SIGHTED = "A red pixel."
_REASON = "image exceeds 5 MB maximum"


def _error(status: int, message: str = _REASON, **headers: str) -> Raw:
    return status, headers, json.dumps({"error": {"message": message}})


def _count(request: dict[str, Any]) -> int:
    """Return how many pictures a request has, in either format."""
    body = str(request["body"])
    return body.count("data:image") + body.count('"media_type"')


def _pictures(server: ModelServer) -> list[int]:
    return [_count(request) for request in server.requests]


def _refuse_pictures(server: ModelServer, status: int = 400) -> None:
    server.answer = server.title = _BLIND
    server.scripted = lambda request: _error(status) if _count(request) else None


def _claude(server: ModelServer) -> BaseLLMClient:
    return AnthropicClient("k", "claude-opus-5-6", base_url=server.url)


def _openai(server: ModelServer) -> BaseLLMClient:
    return OpenAICompatibleClient(f"{server.url}/v1", "mine", "key")


@pytest.fixture
def servers(start_server: Callable[[], ModelServer]) -> tuple[ModelServer, ModelServer]:
    """The servers of a first model that refuses pictures, and of a second one that reads them."""
    first, second = start_server(), start_server()
    _refuse_pictures(first)
    second.answer = second.title = _SIGHTED
    return first, second


def _chat(first: BaseLLMClient, second: BaseLLMClient, policy: RetryPolicy) -> ExecutionLoop:
    recorders = HealthRecorder("first", policy), HealthRecorder("second", policy)
    client = ResilientClient(first, policy, recorders[0], [(second, recorders[1])])
    loop = ExecutionLoop(client, ToolRegistry(), SubAgentMemory())
    loop.add_user_message("Hello")
    loop.memory.add_message(Message(role="assistant", content="Hi."))
    source = {"type": "base64", "media_type": "image/png", "data": "AAAA"}
    text = {"type": "text", "text": "What does it show?"}
    picture = {"type": "image", "source": source}
    loop.memory.add_message(Message(role="user", content=[picture, text]))
    return loop


def _ask_again(loop: ExecutionLoop) -> str:
    loop.add_user_message("And what color is it?")
    return loop.run()


@pytest.mark.parametrize("build", [_claude, _openai])
@pytest.mark.parametrize("status", [400, 413, 403])
def test_the_next_model_looks_at_the_picture(
    servers: tuple[ModelServer, ModelServer],
    build: Callable[[ModelServer], BaseLLMClient],
    status: int,
) -> None:
    """The first model answered without the picture, and nobody asked the second one."""
    first, second = servers
    _refuse_pictures(first, status)
    loop = _chat(build(first), _openai(second), RetryPolicy())

    assert loop.run() == _SIGHTED
    assert _ask_again(loop) == _SIGHTED
    assert _pictures(first) == [1]  # It isn't asked again for what it has refused.
    assert _pictures(second) == [1, 1]


def test_a_model_answers_without_the_picture_when_no_model_takes_it(
    servers: tuple[ModelServer, ModelServer],
) -> None:
    first, second = servers
    _refuse_pictures(second)
    loop = _chat(_claude(first), _openai(second), RetryPolicy())

    assert loop.run() == _BLIND
    assert _ask_again(loop) == _BLIND

    assert (_pictures(first), _pictures(second)) == ([1, 0, 0], [1])
    assert f"The reason: {_REASON}" in first.requests[-1]["body"]
    assert first.requests[-1]["stream"]  # The text arrives in parts again.


@pytest.mark.parametrize("status", [429, 401, 500, 503])
def test_an_unusable_second_model_does_not_end_the_chat(
    servers: tuple[ModelServer, ModelServer], status: int
) -> None:
    """The first one answers without the picture, and the second gets it once it's back."""
    first, second = servers
    second.raw = _error(status, "Not now", **{"Retry-After": "30"})
    loop = _chat(_openai(first), _openai(second), RetryPolicy())
    assert loop.run() == _BLIND

    second.raw = None

    assert _ask_again(loop) == _SIGHTED


def test_a_first_model_that_is_busy_does_not_end_the_chat(
    servers: tuple[ModelServer, ModelServer],
) -> None:
    """The second one refuses the picture, and answers without it like after any failure."""
    blind, sighted = servers
    sighted.raw = _error(429, "Not now", **{"Retry-After": "30"})
    loop = _chat(_openai(sighted), _openai(blind), RetryPolicy())
    assert loop.run() == _BLIND

    sighted.raw = None

    assert _ask_again(loop) == _SIGHTED


def test_a_refused_picture_does_not_count_against_the_provider(
    servers: tuple[ModelServer, ModelServer],
) -> None:
    """Text for a model of the same provider would go to another one."""
    first, second = servers
    policy = RetryPolicy(breaker_threshold=1)
    recorder = HealthRecorder("first", policy)
    fallback = (_openai(second), HealthRecorder("second", policy))
    client = ResilientClient(_openai(first), policy, recorder, [fallback])
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    chat = [Message(role="user", content=[picture])]

    client.generate(chat)
    list(client.generate_stream(chat))

    assert recorder.snapshot().breaker == "closed"


def _name_two_vision_models(first: ModelServer, second: ModelServer) -> str:
    return (
        f'[providers.one]\nkind = "anthropic"\nmodel = "claude-opus-5-6"\n'
        f'base_url = "{first.url}"\napi_key_env = "CHOSEN_KEY"\n'
        f'[providers.two]\nkind = "openai-compatible"\nmodel = "gpt-4o"\n'
        f'base_url = "{second.url}/v1"\napi_key_env = "CHOSEN_KEY"\n'
        '[routing.capabilities]\nvision = ["claude-opus-5-6", "gpt-4o"]\n'
    )


@pytest.mark.usefixtures("decoy")
def test_view_image_asks_the_second_vision_model(
    servers: tuple[ModelServer, ModelServer], chosen: ModelServer, boot: Boot, image: Path
) -> None:
    configure(chosen, more=MAY_READ + _name_two_vision_models(*servers))

    result = _use_tool(boot(), "view_image", path=str(image))

    assert _SIGHTED in result
    assert [_pictures(server) for server in servers] == [[1], [1]]


@pytest.fixture
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Add up the waits of Hachi and of the SDK, instead of sleeping."""
    waits: list[float] = []

    class _Clock:
        def __getattr__(self, name: str) -> object:
            return getattr(time, name)

        def sleep(self, seconds: float) -> None:
            waits.append(seconds)

    monkeypatch.setattr("hachi.core.agent._retry_wait.pause", waits.append, raising=False)
    monkeypatch.setattr("hachi.core.resilience.pause", waits.append)
    monkeypatch.setattr("anthropic._base_client.time", _Clock())
    return waits


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("asked", ["30", "60"])
def test_view_image_waits_about_a_minute_for_a_limited_model(
    servers: tuple[ModelServer, ModelServer],
    chosen: ModelServer,
    boot: Boot,
    image: Path,
    slept: list[float],
    asked: str,
) -> None:
    """BB-813: it slept for up to 6 minutes, and no Stop could end that."""
    for server in servers:
        server.raw = _error(429, "Limited", **{"Retry-After": asked})
    configure(chosen, more=MAY_READ + _name_two_vision_models(*servers))

    result = _use_tool(boot(), "view_image", path=str(image))

    assert "Limited" in result
    assert int(asked) <= sum(slept) <= 70


@pytest.mark.usefixtures("decoy")
def test_view_image_outlasts_a_short_limit(
    servers: tuple[ModelServer, ModelServer],
    chosen: ModelServer,
    boot: Boot,
    image: Path,
    slept: list[float],
) -> None:
    second = servers[1]
    limited = _error(429, "Limited", **{"Retry-After": "20"})
    second.scripted = lambda request: None if sum(slept) >= 20 else limited
    configure(chosen, more=MAY_READ + _name_two_vision_models(*servers))

    assert _SIGHTED in _use_tool(boot(), "view_image", path=str(image))


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("second", ["refuses it too", "has a wrong key"])
def test_view_image_says_why_no_vision_model_took_the_picture(
    servers: tuple[ModelServer, ModelServer],
    chosen: ModelServer,
    boot: Boot,
    image: Path,
    second: str,
) -> None:
    """An answer of a model that didn't see the picture is no analysis of it."""
    _refuse_pictures(servers[1])
    if second == "has a wrong key":
        servers[1].raw = _error(401, "Invalid key")
    configure(chosen, more=MAY_READ + _name_two_vision_models(*servers))

    result = _use_tool(boot(), "view_image", path=str(image))

    assert _BLIND not in result
    assert _REASON in result


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("then", ["in the same turn", "after a new message"])
@pytest.mark.parametrize("both", [False, True])
def test_view_image_asks_the_provider_in_each_call(
    servers: tuple[ModelServer, ModelServer],
    chosen: ModelServer,
    boot: Boot,
    image: Path,
    then: str,
    both: bool,
) -> None:
    """BB-820: after one error about the credit, no call for that file was sent any more."""
    first, second = servers
    first.scripted = lambda request: None
    first.answer = first.title = _SIGHTED
    first.raw = _error(400, "Your credit balance is too low")
    vision = _name_two_vision_models(first, second)
    configure(chosen, more=MAY_READ + (vision if both else vision.replace(', "gpt-4o"]', "]")))
    session = boot()
    result = _use_tool(session, "view_image", path=str(image))
    assert ("credit balance" in result) != both

    first.raw = None
    if then == "after a new message":
        session.chat("I bought more credit.")

    assert _SIGHTED in _use_tool(session, "view_image", path=str(image))
    assert (_pictures(first), _pictures(second)) == ([1, 1], [1] if both else [])
