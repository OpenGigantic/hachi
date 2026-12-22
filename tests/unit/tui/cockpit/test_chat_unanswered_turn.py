"""What the TUI chat shows for a turn that ended without an answer, or failed (BB-374)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from textual.app import App, ComposeResult
from textual.widgets import Input

from hachi.client.gateway import GatewayClient
from hachi.tui.cockpit.data import CockpitData
from hachi.tui.cockpit.views.chat import ChatView

_NOTICE = "The model sent an empty reply. Send the message again."
_EMPTY = {"session_id": "s1", "response": "", "outcome": "empty", "notice": _NOTICE}
_STOPPED = {"session_id": "s1", "response": "[MARKER] why", "notice": "It stopped."}
_FAILED = {"code": "provider_unavailable", "message": "the model server refused the key"}

_ENDED = ("session.chat.completed", {"outcome": "step_limit", "notice": "It stopped."})

Event = tuple[str, dict[str, Any]]
Answers = Callable[..., list[str]]


class _ChatHost(App[None]):
    """A host for the chat view."""

    def compose(self) -> ComposeResult:
        yield ChatView(id="view-chat")


@pytest.fixture
def replies(monkeypatch: pytest.MonkeyPatch) -> Answers:
    """Return a function that sends one prompt per answer and returns Hachi's lines."""

    def _replies(*answers: tuple[int, dict[str, Any]], events: tuple[Event, ...] = ()) -> list[str]:
        real_client = httpx.Client
        waiting = iter(answers)
        frames = "".join(
            f"data: {json.dumps({'event_type': kind, 'payload': payload})}\n\n"
            for kind, payload in events
        )

        def _handle(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/stream"):
                return httpx.Response(200, text=frames, request=request)
            if request.url.path.endswith("/messages"):
                status, body = next(waiting)
                return httpx.Response(status, json=body, request=request)
            return httpx.Response(200, json={"session_id": "s1"}, request=request)

        def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
            kwargs["transport"] = httpx.MockTransport(_handle)
            return real_client(*args, **kwargs)

        monkeypatch.setattr(httpx, "Client", _fake_client)

        async def _body() -> list[str]:
            async with _ChatHost().run_test(headless=True) as pilot:
                chat = pilot.app.query_one(ChatView)
                chat.populate(CockpitData(GatewayClient("http://gateway.test")))
                composer = chat.query_one(Input)
                composer.focus()
                for _ in answers:
                    composer.value = "hello"
                    await pilot.press("enter")
                    await pilot.app.workers.wait_for_complete()
                    await pilot.pause()
                assert not any(m.is_streaming for m in chat._messages)
                return [m.text for m in chat._messages if m.speaker == "hachi"]

        return asyncio.run(_body())

    return _replies


def test_an_empty_reply_says_so(replies: Answers) -> None:
    """BB-374: the reply line stayed blank."""
    assert replies((200, _EMPTY)) == [_NOTICE]


def test_a_turn_that_stopped_shows_the_notice_and_not_the_marker(replies: Answers) -> None:
    assert replies((200, _STOPPED)) == ["It stopped."]


def test_the_notice_follows_the_text_that_was_streamed(replies: Answers) -> None:
    """BB-374: a turn that stopped after some text looked like a finished one."""
    text = ("text.stream.delta", {"text": "I'll look."})
    assert replies((200, _STOPPED), events=(text, _ENDED)) == ["I'll look.\n\nIt stopped."]


def test_the_notice_is_shown_once_when_the_stream_and_the_answer_have_it(replies: Answers) -> None:
    assert replies((200, _STOPPED), events=(_ENDED,)) == ["It stopped."]


def test_a_failed_turn_says_why_after_an_earlier_reply(replies: Answers) -> None:
    """BB-374: the error was shown only when the conversation had no reply yet."""
    first, second = replies((200, {"response": "Hi."}), (503, _FAILED))
    assert first == "Hi."
    assert "the model server refused the key" in second
