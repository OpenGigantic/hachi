"""A picture that a chat looks at reaches the model, in the format of its provider (BB-774)."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from hachi.core.llm import AnthropicClient, Message, OpenAICompatibleClient
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, configure
from tests.integration.test_chat_provider import (
    MAY_READ,
    PIXEL,
    Boot,
    _cloud_section,
    _use_tool,
    cloud,
    image,
)

__all__ = ["cloud", "image"]  # Fixtures.

_DATA = base64.b64encode(PIXEL).decode()
_URL = f"data:image/png;base64,{_DATA}"
_OPENAI_PICTURE = {"type": "image_url", "image_url": {"url": _URL}}
_CLAUDE_PICTURE = {
    "type": "image",
    "source": {"type": "base64", "media_type": "image/png", "data": _DATA},
}


def _look(session: AgentSession, server: ModelServer, path: object) -> str:
    server.calls = [{"name": "view_image", "input": {"path": str(path)}}]
    return session.chat("What does the picture show?")


def _messages(request: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for m in json.loads(request["body"])["messages"] if m["role"] != "system"]


def _client(server: ModelServer) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(f"{server.url}/v1", "mine", "key")


def test_a_picture_reaches_an_openai_compatible_model(
    chosen: ModelServer, boot: Boot, image: object
) -> None:
    """BB-774: the model read "Loaded image", and got no picture."""
    configure(chosen, "openai-compatible", "mine", more=MAY_READ)

    _look(boot(), chosen, image)

    result, shown = _messages(chosen.requests[-1])[-2:]
    assert result["role"] == "tool"
    assert "Loaded image" in result["content"]  # A tool message can hold only text.
    assert shown["role"] == "user"
    assert _OPENAI_PICTURE in shown["content"]


def test_a_picture_reaches_the_model_that_the_settings_name_for_pictures(
    chosen: ModelServer, cloud: ModelServer, boot: Boot, image: object
) -> None:
    configure(chosen, more="[routing]\nauto = true\n" + MAY_READ + _cloud_section(cloud))

    _use_tool(boot(), "view_image", path=str(image))

    [message] = _messages(cloud.requests[-1])
    assert _OPENAI_PICTURE in message["content"]


def test_a_chat_goes_on_with_a_model_that_refuses_pictures(
    chosen: ModelServer, boot: Boot, image: object
) -> None:
    """The picture stays in the history, so it would end each later message too."""
    chosen.refuses = "image_url"
    configure(chosen, "openai-compatible", "mine", more=MAY_READ)
    session = boot()

    assert _look(session, chosen, image) == "Noted."
    assert session.chat("Never mind.") == "Noted."

    [result] = [m for m in _messages(chosen.requests[-1]) if m["role"] == "tool"]
    assert "refused this picture" in result["content"]


def test_a_refused_picture_is_sent_only_once_in_a_turn(chosen: ModelServer) -> None:
    chosen.refuses = "image_url"
    client = _client(chosen)
    messages = [Message(role="user", content=[_OPENAI_PICTURE])]

    client.generate(messages)
    client.generate(messages)

    assert ["image_url" in request["body"] for request in chosen.requests] == [True, False, False]


def test_a_refusal_for_another_reason_keeps_the_picture(chosen: ModelServer) -> None:
    client = _client(chosen)
    messages = [Message(role="user", content=[_OPENAI_PICTURE, {"type": "text", "text": "Hi."}])]
    chosen.raw = (400, {}, json.dumps({"error": {"message": "The request is too long."}}))
    with pytest.raises(Exception, match="400"):
        client.generate(messages)
    chosen.raw = None

    client.generate(messages)

    assert _OPENAI_PICTURE in _messages(chosen.requests[-1])[0]["content"]


def test_one_bad_picture_does_not_take_the_others_with_it(chosen: ModelServer) -> None:
    client = _client(chosen)
    good = Message(role="user", content=[_OPENAI_PICTURE])
    client.generate([good])
    chosen.refuses = "a-broken-one"
    bad = {"type": "image_url", "image_url": {"url": "data:image/png;base64,a-broken-one"}}

    client.generate([good, Message(role="user", content=[bad])])

    first, second = _messages(chosen.requests[-1])
    assert _OPENAI_PICTURE in first["content"]
    assert "refused this picture" in second["content"]


@pytest.mark.parametrize("picture", [_OPENAI_PICTURE, _CLAUDE_PICTURE])
def test_the_results_of_one_step_stay_together(
    chosen: ModelServer, picture: dict[str, Any]
) -> None:
    calls = [{"type": "tool_use", "id": i, "name": "view_image", "input": {}} for i in ("a", "b")]
    text = {"type": "text", "text": "Loaded."}
    results = [
        {"type": "tool_result", "tool_use_id": i, "content": [picture, text]} for i in ("a", "b")
    ]

    _client(chosen).generate(
        [Message(role="assistant", content=calls), Message(role="user", content=results)]
    )

    messages = _messages(chosen.requests[-1])
    assert [m["role"] for m in messages] == ["assistant", "tool", "tool", "user"]
    assert messages[-1]["content"].count(_OPENAI_PICTURE) == 2


def test_claude_gets_a_picture_from_a_chat_that_began_with_another_model(
    chosen: ModelServer,
) -> None:
    client = AnthropicClient("key", "claude-opus-4-8", base_url=chosen.url)
    result = {"type": "tool_result", "tool_use_id": "a", "content": [_OPENAI_PICTURE]}

    client.generate([Message(role="user", content=[result, _OPENAI_PICTURE])])

    [message] = _messages(chosen.requests[-1])
    assert message["content"][0]["content"] == [_CLAUDE_PICTURE]
    assert message["content"][1]["source"] == _CLAUDE_PICTURE["source"]
