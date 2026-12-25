"""The OpenAI-compatible ``/v1`` routes: chat completions and the model list."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Sequence
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, Request, Response, params

from hachi.core.security import RateLimiter
from hachi.gateway._startup import resolve_thread_limiter
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.openai_chat import (
    ChatStream,
    complete_chat_turn,
    stream_chat_turn,
    unrecognized_model_error,
)
from hachi.gateway.openai_errors import OpenAIRoute
from hachi.gateway.openai_messages import read_conversation
from hachi.gateway.openai_turn import ChatTurn
from hachi.gateway.schemas.openai import OpenAIChatRequest

# What a server logs when the client hung up before the answer. Nobody receives it.
_CLIENT_LEFT = 499


def build_openai_router(
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
    openai_limiter: RateLimiter,
) -> APIRouter:
    """Build the openai router from what create_gateway_app passes in."""
    # OpenAI-compatible facade: lets users point Open WebUI / LibreChat / any
    # OpenAI client at Hachi. The client keeps the conversation and sends all of it
    # with each request, which gets an agent of its own for one turn.
    openai_compat = APIRouter(
        tags=["openai"], dependencies=protected_dependencies, route_class=OpenAIRoute
    )
    _add_chat_route(openai_compat, control_plane, _require_auth, openai_limiter)
    _add_models_route(openai_compat, control_plane)
    return openai_compat


def _add_chat_route(
    openai_compat: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    openai_limiter: RateLimiter,
) -> None:
    """Add the route that answers a chat completion, streamed or whole."""
    # Turns get threads of their own, so the other routes keep theirs.
    turn_threads = anyio.CapacityLimiter(resolve_thread_limiter())

    @openai_compat.post("/v1/chat/completions")
    async def openai_chat_completions(payload: OpenAIChatRequest, request: Request) -> Any:
        # H6: resolve the caller's identity so a facade session created below is
        # stamped with an owner, same as the normal POST /sessions route.
        caller_hash = _require_auth(request)
        conversation = read_conversation(payload.messages)
        # BB-58: key the rate limiter per-principal (the same caller_hash H6 uses
        # for session ownership) instead of one shared global bucket. Otherwise
        # one caller exhausting the limit locks out every other caller too.
        # ``caller_hash`` is None in no-auth mode; fall back to a fixed key there
        # since there is no notion of distinct principals without auth.
        rate_key = caller_hash or "anonymous"
        if not openai_limiter.allow(rate_key):
            raise HTTPException(status_code=429, detail="rate limit exceeded; slow down")

        # BB-58: validate (not silently ignore) the requested model.
        requested_model = (payload.model or "").strip()
        if requested_model:
            model_error = await unrecognized_model_error(control_plane, requested_model)
            if model_error is not None:
                raise HTTPException(status_code=400, detail=model_error)

        turn = ChatTurn(
            chat_id=f"chatcmpl-{uuid.uuid4().hex[:24]}",
            created=int(time.time()),
            model=payload.model or "hachi",
            prompt=conversation.prompt,
            caller_hash=caller_hash,
            history=conversation.history,
            includes_usage=bool(payload.stream_options and payload.stream_options.include_usage),
        )

        if not payload.stream:
            body = await complete_chat_turn(control_plane, request, turn, turn_threads)
            return Response(status_code=_CLIENT_LEFT) if body is None else body

        chunks = stream_chat_turn(control_plane, request, turn, turn_threads)
        first = await anext(chunks, None)
        return Response(status_code=_CLIENT_LEFT) if first is None else ChatStream(first, chunks)


def _add_models_route(openai_compat: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the route that lists the models in the OpenAI format."""

    @openai_compat.get("/v1/models")
    async def openai_models() -> Any:
        data: list[dict[str, Any]] = []
        try:
            models = await anyio.to_thread.run_sync(control_plane.models)
            for item in models if isinstance(models, list) else []:
                model_id = item.get("id") if isinstance(item, dict) else str(item)
                if model_id:
                    data.append({"id": model_id, "object": "model", "owned_by": "hachi"})
        except Exception:
            pass
        if not data:
            data = [{"id": "hachi", "object": "model", "owned_by": "hachi"}]
        return {"object": "list", "data": data}
