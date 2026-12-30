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
_FIRST = "The first model sees a red pixel."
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


def _let_it_call_a_tool(server: ModelServer, steps: int, then: Callable[[], None]) -> None:
    """Let the server call a tool in that many steps, before *then* happens."""
    function = {"name": "missing_tool", "arguments": "{}"}
    message = {"content": "", "tool_calls": [{"id": "call-1", "function": function}]}
    reply = {"choices": [{"message": message, "finish_reason": "tool_calls"}], "usage": {}}
    left = [None] * steps

    def _call(_request: dict[str, Any]) -> Raw | None:
        if not left:
            return None
        left.pop()
        if not left:
            then()
        return 200, {}, json.dumps(reply)

    server.scripted = _call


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
    assert _pictures(first) == [1, 1]  # Once for each message, because nothing was proven.
    assert _pictures(second) == [1, 1]


def test_a_model_answers_without_the_picture_when_no_model_takes_it(
    servers: tuple[ModelServer, ModelServer],
) -> None:
    first, second = servers
    _refuse_pictures(second)
    loop = _chat(_claude(first), _openai(second), RetryPolicy())

    assert loop.run() == _BLIND
    assert _ask_again(loop) == _BLIND

    # The first has proven that it doesn't take the picture, and the second hasn't.
    assert (_pictures(first), _pictures(second)) == ([1, 1, 0, 0], [1, 1])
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


_OTHER_ERRORS = {
    "credit": (400, "Your credit balance is too low to access the API"),
    "missing": (404, "model not found, still pulling"),
    "loading": (400, "Model is loading"),
}


@pytest.fixture
def ill(
    servers: tuple[ModelServer, ModelServer], request: pytest.FixtureRequest
) -> tuple[ModelServer, ModelServer]:
    """The same servers, but the first reads pictures too, and fails for another reason."""
    first, second = servers
    first.scripted = lambda request: None
    first.answer = first.title = _FIRST
    first.raw = _error(*_OTHER_ERRORS[request.param])
    return first, second


@pytest.fixture
def ill_with_credit(
    servers: tuple[ModelServer, ModelServer],
) -> tuple[ModelServer, ModelServer]:
    first, second = servers
    first.scripted = lambda request: None
    first.raw = _error(*_OTHER_ERRORS["credit"])
    return first, second


_each_other_error = pytest.mark.parametrize("ill", _OTHER_ERRORS, indirect=True)


@_each_other_error
@pytest.mark.parametrize("build", [_claude, _openai])
def test_a_model_is_back_with_the_next_message_after_another_error(
    ill: tuple[ModelServer, ModelServer], build: Callable[[ModelServer], BaseLLMClient]
) -> None:
    """BB-821: it was never asked again, because the error counted against the picture."""
    first, second = ill
    loop = _chat(build(first), _openai(second), RetryPolicy())
    assert loop.run() == _SIGHTED

    first.raw = None

    assert [_ask_again(loop), _ask_again(loop)] == [_FIRST, _FIRST]
    assert (_pictures(first), _pictures(second)) == ([1, 1, 1], [1])


@_each_other_error
@pytest.mark.parametrize("when", ["next message", "next step"])
def test_a_model_that_is_back_sees_the_picture_when_the_other_one_fails(
    ill: tuple[ModelServer, ModelServer], when: str
) -> None:
    """BB-821: it answered without the picture, with a note that blamed the credit."""
    first, second = ill
    loop = _chat(_openai(first), _openai(second), RetryPolicy())

    def _swap() -> None:
        first.raw, second.raw = None, _error(429, "Not now", **{"Retry-After": "30"})

    if when == "next step":
        _let_it_call_a_tool(second, 1, _swap)
        assert loop.run() == _FIRST
    else:
        assert loop.run() == _SIGHTED
        _swap()
        assert _ask_again(loop) == _FIRST

    assert _ask_again(loop) == _FIRST
    assert all(_count(request) == 1 for request in first.requests)
    assert not any("refused this picture" in request["body"] for request in first.requests)


def test_a_model_that_refuses_a_picture_is_asked_once_in_a_message(
    servers: tuple[ModelServer, ModelServer],
) -> None:
    first, second = servers
    _let_it_call_a_tool(second, 2, lambda: None)
    loop = _chat(_openai(first), _openai(second), RetryPolicy())

    assert loop.run() == _SIGHTED

    assert (_pictures(first), _pictures(second)) == ([1], [1, 1, 1])


def test_a_message_that_replaces_another_one_is_a_new_message(
    ill_with_credit: tuple[ModelServer, ModelServer],
) -> None:
    """BB-821: a chat that was shortened can have as many messages as before."""
    first, second = ill_with_credit
    policy = RetryPolicy()
    fallback = (_openai(second), HealthRecorder("second", policy))
    client = ResilientClient(_openai(first), policy, HealthRecorder("first", policy), [fallback])
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    look = Message(role="user", content=[picture])
    client.generate([look, Message(role="user", content="What is it?")])

    first.raw = None
    client.generate([look, Message(role="user", content="And now?")])

    assert (_pictures(first), _pictures(second)) == ([1, 1], [1])


@pytest.mark.parametrize("status", [400, 401, 429, 500])
def test_a_chat_goes_on_when_the_first_model_refuses_with_an_unclear_error(
    servers: tuple[ModelServer, ModelServer], status: int
) -> None:
    """Some servers answer a picture with a 500 (BB-789), and the second model is no help."""
    first, second = servers
    _refuse_pictures(first, 500)
    second.raw = _error(status, "Not now")
    loop = _chat(_openai(first), _openai(second), RetryPolicy(backoff_base_s=0))

    assert [loop.run(), _ask_again(loop)] == [_BLIND, _BLIND]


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


@pytest.mark.usefixtures("decoy")
def test_view_image_asks_a_model_that_refused_only_once_in_a_call(
    servers: tuple[ModelServer, ModelServer],
    chosen: ModelServer,
    boot: Boot,
    image: Path,
    slept: list[float],
) -> None:
    """The second one is limited, so the call is repeated after a wait."""
    first, second = servers
    limited = _error(429, "Limited", **{"Retry-After": "20"})
    second.scripted = lambda request: None if sum(slept) >= 20 else limited
    configure(chosen, more=MAY_READ + _name_two_vision_models(*servers))

    assert _SIGHTED in _use_tool(boot(), "view_image", path=str(image))
    assert _pictures(first) == [1]


@pytest.mark.usefixtures("decoy", "slept")
@pytest.mark.parametrize("name", ["claude-opus-5-6", "gpt-4o"])
def test_view_image_does_not_call_a_failure_of_the_server_a_refusal(
    servers: tuple[ModelServer, ModelServer],
    chosen: ModelServer,
    boot: Boot,
    image: Path,
    name: str,
) -> None:
    """BB-823: the second failure was reported as "refused a picture"."""
    for server in servers:
        server.raw = _error(500, "Something broke")
    both = '"claude-opus-5-6", "gpt-4o"'
    models = _name_two_vision_models(*servers).replace(both, f'"{name}"')
    configure(chosen, more=MAY_READ + models)
    session = boot()

    results = [_use_tool(session, "view_image", path=str(image)) for _call in range(2)]

    assert not any("refused" in result for result in results)
    assert "failed twice with a picture. The reason: Something broke." in results[1]
