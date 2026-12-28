"""Serve an OpenAI-compatible chat completion from one Hachi agent turn.

``POST /v1/chat/completions`` calls these after it checks auth, the rate limit, and the
request, so the handler only parses the request and picks the reply shape.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any

import anyio
from fastapi import Request
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.openai_errors import error_event
from hachi.gateway.openai_turn import Answer, ChatTurn, run_turn

# A stream starts with the model's first text, so an earlier error is still an HTTP error.
# After this long it starts anyway, before a client or a proxy gives up.
_QUIET_SECONDS = 10.0


async def unrecognized_model_error(
    control_plane: GatewayControlPlane, requested_model: str
) -> str | None:
    """Return a message when the model isn't one the control plane knows, else None.

    BB-58: when the control plane has allowlist data (list_all_models, the same data
    that powers GET /config/models/all), an unrecognized model id is rejected instead
    of silently replaced by a default. When no allowlist data is wired (handler not
    attached), this fails open because there is nothing to validate against.
    """
    try:
        all_models = await anyio.to_thread.run_sync(control_plane.list_all_models)
    except Exception:
        all_models = {}
    known_models: set[str] = set()
    if isinstance(all_models, dict):
        for ids in all_models.values():
            if isinstance(ids, list):
                known_models.update(str(i) for i in ids)
    if known_models and requested_model not in known_models:
        return f"model '{requested_model}' is not recognized or allowed"
    return None


def completion_body(turn: ChatTurn, reply: str, answer: Answer | None = None) -> dict[str, Any]:
    """Return the non-streaming ``chat.completion`` response for a finished turn.

    Args:
        turn: The request.
        reply: The text of the answer.
        answer: How the answer ended and what it used. Defaults to a whole answer.
    """
    answer = answer or Answer(reply)
    return {
        "id": turn.chat_id,
        "object": "chat.completion",
        "created": turn.created,
        "model": turn.model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": reply},
                "finish_reason": _finish_reason(answer),
            }
        ],
        "usage": answer.usage,
    }


async def complete_chat_turn(
    control_plane: GatewayControlPlane,
    request: Request,
    turn: ChatTurn,
    threads: anyio.CapacityLimiter | None = None,
) -> dict[str, Any] | None:
    """Run the turn and return the ``chat.completion`` response, or None if the client left."""
    async with aclosing(run_turn(control_plane, turn, threads)) as parts:
        async for part in parts:
            if isinstance(part, Answer):
                return completion_body(turn, part.text, part)
            if await request.is_disconnected():
                break
    return None


async def stream_chat_turn(
    control_plane: GatewayControlPlane,
    request: Request,
    turn: ChatTurn,
    threads: anyio.CapacityLimiter | None = None,
) -> AsyncGenerator[str, None]:
    """Run the turn and yield OpenAI SSE chunks: a role chunk, the text deltas, then the end.

    A client that disconnects stops the turn. An error before the first chunk is raised, so
    it can be the response. A later one is an error event, and the stream has no end chunk.
    """
    starts_at = anyio.current_time() + _QUIET_SECONDS
    has_started = False
    try:
        async with aclosing(run_turn(control_plane, turn, threads)) as parts:
            async for part in parts:
                if not has_started and (part or anyio.current_time() > starts_at):
                    has_started = True
                    yield _chunk(turn, {"role": "assistant"}, None)
                if await request.is_disconnected():
                    return
                if isinstance(part, Answer):
                    for chunk in _end_chunks(turn, part):
                        yield chunk
                elif part:
                    yield _chunk(turn, {"content": part}, None)
    except Exception as error:  # The stream is the boundary to an OpenAI client.
        if not has_started:
            raise
        yield await error_event(request, error)


class ChatStream(StreamingResponse):
    """Sends a stream of chunks, and closes it when the response ends, however it ends.

    When the client hangs up, the server stops asking for chunks. Only closing the stream
    tells the turn behind it to stop (BB-414).
    """

    def __init__(self, first: str, rest: AsyncGenerator[str, None]) -> None:
        self._rest = rest
        self._chunks = _with_first(first, rest)
        super().__init__(
            self._chunks,
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the response."""
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self._chunks.aclose()
                await self._rest.aclose()


async def _with_first(first: str, rest: AsyncGenerator[str, None]) -> AsyncGenerator[str, None]:
    yield first
    async for chunk in rest:
        yield chunk


def _finish_reason(answer: Answer) -> str:
    return "length" if answer.is_cut_off else "stop"


def _end_chunks(turn: ChatTurn, answer: Answer) -> list[str]:
    """Return what follows the text of an answer."""
    chunks = [_chunk(turn, {}, _finish_reason(answer))]
    if turn.includes_usage:
        chunks.append(_event({**_chunk_head(turn), "choices": [], "usage": answer.usage}))
    return [*chunks, "data: [DONE]\n\n"]


def _chunk(turn: ChatTurn, delta: dict[str, Any], finish_reason: str | None) -> str:
    choice = {"index": 0, "delta": delta, "finish_reason": finish_reason}
    return _event({**_chunk_head(turn), "choices": [choice]})


def _chunk_head(turn: ChatTurn) -> dict[str, Any]:
    return {
        "id": turn.chat_id,
        "object": "chat.completion.chunk",
        "created": turn.created,
        "model": turn.model,
    }


def _event(data: dict[str, Any]) -> str:
    return f"data: {json.dumps(data)}\n\n"
