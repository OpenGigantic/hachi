"""A failure that isn't about a picture leaves it in the chat, and costs no extra calls."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import (
    AnthropicClient,
    BaseLLMClient,
    Message,
    OpenAICompatibleClient,
    PictureRefusedError,
    require_pictures,
)
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, Raw, configure
from tests.integration.test_chat_provider import MAY_READ, PIXEL, Boot, image

__all__ = ["image"]  # A fixture.

pytestmark = pytest.mark.usefixtures("decoy")

_EVENTS = {"Content-Type": "text/event-stream"}
_BAD = bytes(8)  # What the pictures end with that the provider can't read.
_BAD_IN_BASE64 = "RU5ErkJgggAAAA"
_ONE_AT_A_TIME = "takes only one picture at a time"


def _error(status: int, message: str = "Internal error", **headers: str) -> Raw:
    return status, headers, json.dumps({"error": {"message": message}})


_UNCLEAR = {
    "a server error": _error(500),
    "an error in the stream": (200, _EVENTS, f"data: {_error(200, 'Rate limit reached')[2]}\n\n"),
    "a stream that stops": (200, _EVENTS, 'data: {"choices": [{"delta": {}}]}\n\n'),
}


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hachi.core.agent._loop._LLM_RETRY_BASE_DELAY", 0.01)


def _count(request: dict[str, Any]) -> int:
    """Return how many pictures a request has, in either format."""
    body = str(request["body"])
    return body.count("data:image") + body.count('"media_type"')


def _pictures(server: ModelServer) -> list[int]:
    return [_count(request) for request in server.requests if request["stream"]]


def _last_chat(server: ModelServer) -> str:
    """Return the last request of the chat, and not one that saves memories."""
    return str([request["body"] for request in server.requests if request["stream"]][-1])


def _fail(server: ModelServer, answers: Iterable[Raw]) -> None:
    """Make the next chat calls get *answers*, and the ones after them a reply."""
    waiting = iter(answers)
    server.scripted = lambda request: next(waiting, None) if request["stream"] else None


def _refuse(message: str = "Could not process image") -> Callable[[dict[str, Any]], Raw | None]:
    return lambda request: _error(400, message) if _BAD_IN_BASE64 in request["body"] else None


def _start(server: ModelServer, boot: Boot) -> AgentSession:
    configure(server, "openai-compatible", "mine", more=MAY_READ)
    return boot()


def _look(session: AgentSession, server: ModelServer, path: Path) -> str:
    server.calls = [{"name": "view_image", "input": {"path": str(path)}}]
    return session.chat("What does the picture show?")


def _save(image: Path, name: str, ending: bytes) -> Path:
    path = image.with_name(name)
    path.write_bytes(PIXEL + ending)
    return path


@pytest.mark.parametrize("way", _UNCLEAR)
def test_a_picture_that_was_answered_outlasts_the_failures_of_the_server(
    chosen: ModelServer, boot: Boot, image: Path, way: str
) -> None:
    """BB-805: two failures in a row cost the picture for the rest of the chat."""
    session = _start(chosen, boot)
    _look(session, chosen, image)
    _fail(chosen, [_UNCLEAR[way]] * 2)
    asked = len(_pictures(chosen))

    for _ in range(3):
        try:
            answer = session.chat("And what color is it?")
        except Exception:  # Some of these failures are shown to the person at once.
            continue

    assert answer == "Noted."
    assert set(_pictures(chosen)[asked:]) == {1}
    assert "refused this picture" not in _last_chat(chosen)


def test_two_pictures_outlast_the_failures_of_the_server(
    chosen: ModelServer, boot: Boot, image: Path
) -> None:
    session = _start(chosen, boot)
    _look(session, chosen, image)
    _look(session, chosen, _save(image, "second.png", b"\0"))
    _fail(chosen, [_error(500)] * 2)

    assert session.chat("Compare them.") == "Noted."
    assert _pictures(chosen)[-1] == 2
    assert _ONE_AT_A_TIME not in _last_chat(chosen)


def test_a_new_picture_comes_back_after_the_failures_of_the_server(
    chosen: ModelServer, boot: Boot, image: Path
) -> None:
    """No model has answered with the picture yet, so it could be the reason."""
    session = _start(chosen, boot)
    chosen.scripted = lambda request: _error(500) if _count(request) else None
    assert _look(session, chosen, image) == "Noted."
    assert "refused this picture" in _last_chat(chosen)
    assert "Internal error" in _last_chat(chosen)

    chosen.scripted = lambda request: None
    session.chat("And now?")

    assert _pictures(chosen)[-1] == 1


def test_a_picture_that_is_loaded_again_is_sent_again(chosen: ModelServer) -> None:
    client = OpenAICompatibleClient(f"{chosen.url}/v1", "mine", "key")
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    result = {"type": "tool_result", "tool_use_id": "a", "content": [picture]}
    chat = [Message(role="user", content="Look."), Message(role="user", content=[result])]
    chosen.scripted = lambda request: _error(500) if _count(request) else None
    with pytest.raises(Exception, match="500"):
        client.generate(chat)
    client.generate(chat)
    client.generate(chat)
    assert [_count(request) for request in chosen.requests] == [1, 1, 0, 0]

    chosen.scripted = lambda request: None
    client.generate([*chat, Message(role="user", content=[result])])

    assert _count(chosen.requests[-1]) == 2


def _result(*pictures: str) -> Message:
    """Return the message with what ``view_image`` found in one step."""
    blocks = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}
        for data in pictures
    ]
    results = [{"type": "tool_result", "tool_use_id": "a", "content": [each]} for each in blocks]
    return Message(role="user", content=results)


def test_all_pictures_that_are_loaded_again_in_one_step_are_sent_again(
    chosen: ModelServer,
) -> None:
    """BB-820: only the last one came back, so four of them took four steps."""
    chosen.scripted = lambda request: _error(400) if "base64,BADA" in request["body"] else None
    client = _openai(chosen)
    good = ["AAAA", "BBBB", "CCCC", "DDDD"]
    chat = [Message(role="user", content="Compare."), _result("BADA", *good)]
    client.generate(chat)

    chat += [Message(role="assistant", content="Again."), _result(*good[:-1])]
    client.generate(chat)

    assert [_count(request) for request in chosen.requests] == [5, 1, 4]


def test_a_picture_of_a_new_call_is_sent_even_if_it_was_refused_before(
    chosen: ModelServer,
) -> None:
    """BB-820: the provider was never asked about that picture again."""
    chosen.scripted = lambda request: _error(400) if _count(request) else None
    client = _openai(chosen)
    client.generate([Message(role="user", content="Look."), _result("AAAA")])
    chosen.scripted = lambda request: None

    with require_pictures():
        client.generate([_result("AAAA")])

    assert [_count(request) for request in chosen.requests] == [1, 0, 1]


def test_a_refusal_is_only_about_the_pictures_of_its_request(chosen: ModelServer) -> None:
    """BB-842: of several pictures that were looked at once, a good one was called refused."""
    client = _openai(chosen)
    question, good = Message(role="user", content="Look."), _result("AAAA")
    client.generate([question, good])
    chosen.scripted = lambda request: _error(400) if "BBBB" in str(request["body"]) else None

    with require_pictures():
        with pytest.raises(PictureRefusedError):
            client.generate([question, _result("BBBB")])
        client.generate([question, good])

    assert [_count(request) for request in chosen.requests] == [1, 1, 1]


def test_a_sub_agent_does_not_bring_refused_pictures_back(chosen: ModelServer) -> None:
    """It uses the same model, and its own messages have no pictures."""
    chosen.scripted = lambda request: _error(400) if _count(request) else None
    client = _openai(chosen)
    chat = [Message(role="user", content="Look."), _result("AAAA")]
    client.generate(chat)

    client.generate([Message(role="user", content="A task.")])
    client.generate(chat)

    assert [_count(request) for request in chosen.requests] == [1, 0, 0, 0]


def test_a_chat_that_was_too_long_gets_its_picture_back(
    chosen: ModelServer, boot: Boot, image: Path
) -> None:
    """The provider had answered with the picture, so its refusal is about something else."""
    session = _start(chosen, boot)
    _look(session, chosen, image)
    too_long = _error(400, "This model's maximum context length is 8192 tokens.")
    chosen.scripted = lambda request: too_long if _count(request) else None
    assert session.chat("A long message.") == "Noted."

    chosen.scripted = lambda request: None
    session.chat("Short.")

    assert _pictures(chosen)[-1] == 1


@pytest.mark.parametrize("order", ["bad good", "good bad", "bad good good", "good bad bad"])
def test_an_unreadable_picture_does_not_limit_the_later_ones(
    chosen: ModelServer, boot: Boot, image: Path, order: str
) -> None:
    """BB-806: from then on, the chat had one picture at a time."""
    kinds = order.split()
    paths = [
        _save(image, f"{n}.png", (_BAD if kind == "bad" else b"\0\1") + bytes([n]))
        for n, kind in enumerate(kinds)
    ]
    calls = [
        {
            "index": n,
            "id": f"call-{n}",
            "function": {"name": "view_image", "arguments": json.dumps({"path": str(path)})},
        }
        for n, path in enumerate(paths)
    ]
    step = {"choices": [{"delta": {"tool_calls": calls}, "finish_reason": "tool_calls"}]}
    first = iter([(200, _EVENTS, f"data: {json.dumps(step)}\n\ndata: [DONE]\n\n")])
    chosen.scripted = lambda request: (
        (next(first, None) if request["stream"] else None) or _refuse()(request)
    )
    session = _start(chosen, boot)
    assert session.chat("Compare them.") == "Noted."

    for path in (_save(image, "later.png", b"\0\2"), *paths):
        assert _look(session, chosen, path) == "Noted."
    session.chat("Compare them all.")

    body = _last_chat(chosen)
    assert body.count("refused this picture") >= kinds.count("bad")
    assert _ONE_AT_A_TIME not in body
    assert len(set(_urls(body))) == 1 + kinds.count("good")


def test_two_pictures_that_do_not_fit_together_do_not_limit_the_later_ones(
    chosen: ModelServer, boot: Boot, image: Path
) -> None:
    session = _start(chosen, boot)
    _look(session, chosen, image)
    large = _save(image, "large.png", b"\0")
    chosen.scripted = lambda request: _error(413, "Too large") if _count(request) > 1 else None
    _look(session, chosen, large)
    assert _pictures(chosen)[-1] == 1

    chosen.scripted = lambda request: None
    _look(session, chosen, _save(image, "small.png", b"\0\1"))
    assert _pictures(chosen)[-1] == 2


def _urls(body: str) -> list[str]:
    parts = [m["content"] for m in json.loads(body)["messages"] if isinstance(m["content"], list)]
    return [part["image_url"]["url"] for each in parts for part in each if "image_url" in part]


def _claude(server: ModelServer) -> BaseLLMClient:
    return AnthropicClient("k", "claude-opus-5-6", base_url=server.url)


def _openai(server: ModelServer) -> BaseLLMClient:
    return OpenAICompatibleClient(f"{server.url}/v1", "mine", "key")


def _loop(client: BaseLLMClient, pictures: int) -> ExecutionLoop:
    loop = ExecutionLoop(client, ToolRegistry(), SubAgentMemory())
    loop.add_user_message("Hello")
    loop.memory.add_message(Message(role="assistant", content="Hi."))
    source = {"type": "base64", "media_type": "image/png"}
    shown = [{"type": "image", "source": {**source, "data": f"AAA{n}"}} for n in range(pictures)]
    text = {"type": "text", "text": "Compare them."}
    loop.memory.add_message(Message(role="user", content=[*shown, text]))
    return loop


@pytest.mark.parametrize("build", [_claude, _openai])
@pytest.mark.parametrize("status", [429, 503, 529, 520])
def test_a_refused_picture_is_not_sent_again_to_a_busy_provider(
    chosen: ModelServer, build: Callable[[ModelServer], BaseLLMClient], status: int
) -> None:
    """BB-807: each retry began with all pictures again, so it made four calls."""
    busy = iter([_error(status, "Busy", **{"Retry-After": "0.01"})] * 2)
    chosen.scripted = lambda request: (
        _error(400, "Bad picture") if _count(request) else next(busy, None)
    )

    assert _loop(build(chosen), pictures=2).run() == "Noted."
    assert _pictures(chosen) == [2, 1, 1, 0, 0, 0]


def test_a_server_that_is_down_gets_one_more_call_at_most_for_each_message(
    chosen: ModelServer,
) -> None:
    """BB-807: it got nine calls for a chat with two pictures, and three for one without."""
    chosen.scripted = lambda request: _error(500)

    with pytest.raises(Exception, match="500"):
        _loop(_openai(chosen), pictures=2).run()
    assert _pictures(chosen) == [2, 2, 0, 2]


def test_an_error_in_the_stream_of_claude_can_refuse_a_picture(chosen: ModelServer) -> None:
    """BB-809: such an error has the status 200, so it didn't count as a refusal."""
    error = {"type": "invalid_request_error", "message": "Could not process image"}
    event = f"event: error\ndata: {json.dumps({'type': 'error', 'error': error})}\n\n"
    chosen.scripted = lambda request: (200, _EVENTS, event) if _count(request) else None

    assert _loop(_claude(chosen), pictures=1).run() == "Noted."
    assert _pictures(chosen) == [1, 0]
    assert "The reason: Could not process image" in _last_chat(chosen)
