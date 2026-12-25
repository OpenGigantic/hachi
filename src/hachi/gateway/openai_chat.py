"""Serve an OpenAI-compatible chat completion from one Hachi agent turn.

``POST /v1/chat/completions`` calls these after it checks auth, the rate limit, and the
request, so the handler only parses the request and picks the reply shape.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import anyio
from fastapi import Request

from hachi.gateway._stream_wake import EventBusWakeSignal
from hachi.gateway.control_plane import GatewayControlPlane, GatewayProtocolError

_logger = logging.getLogger(__name__)
_PUSH_FALLBACK_INTERVAL = 0.5
_NO_BUS_FALLBACK_INTERVAL = 0.05
_EVENT_BATCH_LIMIT = 200


@dataclass(frozen=True, slots=True)
class ChatTurn:
    """One chat completion request: its OpenAI id and timestamp, the model, prompt, and caller."""

    chat_id: str
    created: int
    model: str
    prompt: str
    caller_hash: str | None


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


def completion_body(turn: ChatTurn, reply: str) -> dict[str, Any]:
    """Return the non-streaming ``chat.completion`` response for a finished turn."""
    return {
        "id": turn.chat_id,
        "object": "chat.completion",
        "created": turn.created,
        "model": turn.model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": reply},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
    }


async def stream_chat_turn(
    control_plane: GatewayControlPlane, request: Request, turn: ChatTurn
) -> AsyncIterator[str]:
    """Run the turn and yield OpenAI SSE chunks: a role chunk, the text deltas, then the end.

    Each ``text.stream.delta`` event becomes one content chunk, so clients can render
    the reply as it arrives. A client that disconnects cancels the turn.
    """
    # Create/get the session before starting the turn so we can read its events.
    session_key = f"openai-{turn.chat_id}"
    session_id: str = await anyio.to_thread.run_sync(
        lambda: control_plane.get_or_create_session(session_key, owner_token_hash=turn.caller_hash)
    )

    # Snapshot the event cursor so only events from THIS turn are forwarded.
    initial = await anyio.to_thread.run_sync(
        lambda: control_plane.read_session_events(session_id=session_id, after=0, limit=10000)
    )
    cursor = max((e["sequence"] for e in initial.get("events", [])), default=0)

    # OpenAI streaming: role chunk first, then content deltas.
    yield _chunk(turn, {"role": "assistant"}, None)

    # Run the full agent turn in a background task and wake via EventBus push
    # (BB-370) plus an immediate signal when the turn finishes.
    turn_done: asyncio.Event = asyncio.Event()
    wake = EventBusWakeSignal(session_id=session_id, name=f"sse-openai-{session_id}")

    async def _run_turn() -> None:
        try:
            await anyio.to_thread.run_sync(
                lambda: control_plane.send_message(session_id=session_id, prompt=turn.prompt)
            )
        finally:
            turn_done.set()
            wake.signal()

    turn_task: asyncio.Task[None] = asyncio.create_task(_run_turn())
    fallback_interval = _PUSH_FALLBACK_INTERVAL if wake.subscribed else _NO_BUS_FALLBACK_INTERVAL
    try:
        while True:
            if await request.is_disconnected():
                turn_task.cancel()
                # Cancel the worker thread as well as the coroutine.
                await anyio.to_thread.run_sync(control_plane.interrupt, session_id)
                return

            wake.reset()
            done_before_read = turn_done.is_set()
            batch = await anyio.to_thread.run_sync(
                functools.partial(
                    control_plane.read_session_events,
                    session_id=session_id,
                    after=cursor,
                    limit=_EVENT_BATCH_LIMIT,
                )
            )
            events = batch.get("events", [])

            for event in events:
                cursor = event["sequence"]
                chunk = _delta_chunk(turn, event)
                if chunk is not None:
                    yield chunk

            if done_before_read and not events:
                break

            if len(events) < _EVENT_BATCH_LIMIT and not turn_done.is_set():
                await wake.wait(fallback_interval)
    finally:
        wake.close()
        if not turn_task.done():
            await _cancel_and_wait(turn_task)
        await _close_ephemeral_session(control_plane, session_id)

    # Finish chunk signals end of stream.
    yield _chunk(turn, {}, "stop")
    yield "data: [DONE]\n\n"


async def _close_ephemeral_session(control_plane: GatewayControlPlane, session_id: str) -> None:
    """Close the ephemeral OpenAI streaming session so it never leaks a slot (BB-364)."""
    close_fn = getattr(control_plane, "close_session", None)
    if callable(close_fn):
        try:
            await anyio.to_thread.run_sync(close_fn, session_id)
        except GatewayProtocolError:
            _logger.debug("Ephemeral OpenAI session %s already closed", session_id)


def _chunk(turn: ChatTurn, delta: dict[str, Any], finish_reason: str | None) -> str:
    return (
        "data: "
        + json.dumps(
            {
                "id": turn.chat_id,
                "object": "chat.completion.chunk",
                "created": turn.created,
                "model": turn.model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
            }
        )
        + "\n\n"
    )


def _delta_chunk(turn: ChatTurn, event: dict[str, Any]) -> str | None:
    """Return the content chunk for a text delta event with text, else None."""
    if event.get("event_type") == "text.stream.delta":
        text = (event.get("payload") or {}).get("text", "")
        if text:
            return _chunk(turn, {"content": text}, None)
    return None


async def _cancel_and_wait(task: asyncio.Task[None]) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
