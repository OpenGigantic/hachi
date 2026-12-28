"""Tests for the OpenAI-compatible chat completion service."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any, cast

import pytest

from hachi.core.agent import TurnOutcome, read_ending
from hachi.gateway import openai_chat
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.openai_chat import (
    ChatStream,
    ChatTurn,
    completion_body,
    stream_chat_turn,
    unrecognized_model_error,
)
from hachi.gateway.openai_errors import UNANSWERED, ChatCompletionError
from hachi.gateway.turn_endings import ending_fields

TURN = ChatTurn(
    chat_id="chatcmpl-1", created=1700000000, model="hachi", prompt="hi", caller_hash=None
)


class _Plane:
    """Stands in for the agent: lists models, holds one session, and replays turn events."""

    def __init__(self, models: Any = None, events: list[dict[str, Any]] | None = None) -> None:
        self._models = models
        self._events = events or []
        self.calls: list[str] = []
        self.open_sessions: list[str] = []

    def list_all_models(self) -> Any:
        if isinstance(self._models, Exception):
            raise self._models
        return self._models

    def create_session(self, **_request: Any) -> dict[str, Any]:
        self.open_sessions.append("sess-1")
        return {"session_id": "sess-1"}

    def close_session(self, session_id: str) -> dict[str, Any]:
        self.open_sessions.remove(session_id)
        return {}

    def read_session_events(self, session_id: str, after: int, limit: int) -> dict[str, Any]:
        pool = [] if limit == 10000 else self._events
        return {"events": [e for e in pool if e["sequence"] > after]}

    def send_message(self, session_id: str, prompt: str) -> dict[str, Any]:
        self.calls.append(f"send:{prompt}")
        return {}

    def interrupt(self, session_id: str) -> dict[str, Any]:
        self.calls.append("interrupt")
        return {}


class _Request:
    def __init__(self, disconnected: bool) -> None:
        self._disconnected = disconnected

    async def is_disconnected(self) -> bool:
        return self._disconnected


def _plane(plane: _Plane) -> GatewayControlPlane:
    return cast(GatewayControlPlane, plane)


def _check(models: Any, requested: str) -> str | None:
    return asyncio.run(unrecognized_model_error(_plane(_Plane(models)), requested))


def test_a_listed_model_passes() -> None:
    assert _check({"anthropic": ["claude-x"]}, "claude-x") is None


def test_an_unlisted_model_is_reported() -> None:
    assert (
        _check({"anthropic": ["claude-x"]}, "gpt-x") == "model 'gpt-x' is not recognized or allowed"
    )


def test_the_check_fails_open_without_an_allowlist() -> None:
    assert _check({}, "anything") is None
    assert _check(RuntimeError("no handler"), "anything") is None


def test_a_completion_has_the_openai_shape() -> None:
    body = completion_body(TURN, "hello")

    assert body["object"] == "chat.completion"
    assert body["choices"] == [
        {"index": 0, "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}
    ]


def _stream(plane: _Plane, disconnected: bool) -> list[dict[str, Any] | str]:
    async def collect() -> list[str]:
        return [
            chunk
            async for chunk in stream_chat_turn(
                _plane(plane), cast(Any, _Request(disconnected)), TURN
            )
        ]

    chunks = asyncio.run(collect())
    return [
        json.loads(c.removeprefix("data: ")) if c != "data: [DONE]\n\n" else "[DONE]"
        for c in chunks
    ]


def test_a_stream_sends_the_role_then_each_delta_then_the_end() -> None:
    plane = _Plane(
        events=[
            {"sequence": 1, "event_type": "text.stream.delta", "payload": {"text": "Hel"}},
            {"sequence": 2, "event_type": "tool.call", "payload": {}},
            {"sequence": 3, "event_type": "text.stream.delta", "payload": {"text": ""}},
            {"sequence": 4, "event_type": "text.stream.delta", "payload": {"text": "lo"}},
        ]
    )

    chunks = _stream(plane, disconnected=False)

    deltas = [c["choices"][0]["delta"] for c in chunks if isinstance(c, dict)]
    assert deltas == [{"role": "assistant"}, {"content": "Hel"}, {"content": "lo"}, {}]
    assert chunks[-1] == "[DONE]"
    assert plane.calls == ["send:hi"]
    assert plane.open_sessions == []


def test_a_disconnected_client_interrupts_the_turn_and_ends_the_stream() -> None:
    plane = _Plane(
        events=[{"sequence": 1, "event_type": "text.stream.delta", "payload": {"text": "x"}}]
    )

    chunks = _stream(plane, disconnected=True)

    assert [c["choices"][0]["delta"] for c in chunks if isinstance(c, dict)] == [
        {"role": "assistant"}
    ]
    assert "interrupt" in plane.calls
    assert plane.open_sessions == []


def _outcome(reply: str) -> dict[str, Any]:
    return {"response": reply, **ending_fields(read_ending(reply))}


class _SlowPlane(_Plane):
    """Holds each turn until ``may_end`` is set, and ends it with *reply* or an error."""

    def __init__(self, reply: str | Exception = "hello") -> None:
        super().__init__()
        self._reply = reply
        self.may_end = threading.Event()

    def send_message(self, session_id: str, prompt: str) -> dict[str, Any]:
        assert self.may_end.wait(timeout=20)
        if isinstance(self._reply, Exception):
            raise self._reply
        return _outcome(self._reply)


class _ForgetfulPlane(_SlowPlane):
    """Forgets the first stops, as an agent does whose turn hasn't begun."""

    def interrupt(self, session_id: str) -> dict[str, Any]:
        if self.calls.count("interrupt") == 2:
            self.may_end.set()
        return super().interrupt(session_id)


def test_a_stop_repeats_until_the_turn_has_ended() -> None:
    plane = _ForgetfulPlane()

    async def hang_up() -> None:
        stream = stream_chat_turn(_plane(plane), cast(Any, _Request(False)), TURN)
        waiting = asyncio.create_task(anext(stream))
        await asyncio.sleep(0.1)
        waiting.cancel()
        await asyncio.wait({waiting})

    asyncio.run(hang_up())

    assert plane.calls == ["interrupt"] * 3
    assert plane.open_sessions == []


def test_a_client_that_left_before_the_response_still_stops_its_turn() -> None:
    plane = _Plane(
        events=[{"sequence": 1, "event_type": "text.stream.delta", "payload": {"text": "x"}}]
    )

    async def client_is_gone() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def send(_message: Any) -> None:
        """Lose the message, because nobody is there."""

    async def respond() -> None:
        chunks = stream_chat_turn(_plane(plane), cast(Any, _Request(False)), TURN)
        response = ChatStream(await anext(chunks), chunks)
        await response({"type": "http"}, client_is_gone, send)

    asyncio.run(respond())

    assert plane.open_sessions == []


@pytest.mark.parametrize(
    ("reply", "last"),
    [
        ("hello", {"finish_reason": "stop"}),
        ("[CANCELLED]", {"code": "cancelled"}),
        (ChatCompletionError("no", http_status=500, code="broken"), {"code": "broken"}),
    ],
    ids=["answer", "stopped", "error"],
)
def test_a_stream_starts_without_text_when_the_model_takes_long(
    monkeypatch: pytest.MonkeyPatch, reply: str | Exception, last: dict[str, str]
) -> None:
    monkeypatch.setattr(openai_chat, "_QUIET_SECONDS", 0.0)
    plane = _SlowPlane(reply)

    async def collect() -> list[str]:
        stream = stream_chat_turn(_plane(plane), cast(Any, _Request(False)), TURN)
        first = await anext(stream)
        plane.may_end.set()
        return [first, *[chunk async for chunk in stream]]

    events = [c.removeprefix("data: ") for c in asyncio.run(collect())]

    assert json.loads(events[0])["choices"][0]["delta"] == {"role": "assistant"}
    ending = json.loads(events[-2] if reply == "hello" else events[-1])
    assert last.items() <= (ending.get("error") or ending["choices"][0]).items()


@pytest.mark.parametrize("outcome", list(TurnOutcome))
def test_every_ending_is_an_answer_or_an_error(outcome: TurnOutcome) -> None:
    answers = {TurnOutcome.FINISHED, TurnOutcome.CUT_OFF, TurnOutcome.WINDOW_FULL}
    is_answer = outcome in answers

    assert is_answer is (outcome not in UNANSWERED)
