"""The route that finds conversations by what was said in them."""

from __future__ import annotations

from collections.abc import Callable

import anyio
from fastapi import APIRouter, Query, Request

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.sessions import ConversationSearchResponse
from hachi.gateway.session_view import filter_for


def add_search_route(
    sessions: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
) -> None:
    """Add ``GET /sessions/search``. Call this before the routes that take a session's id."""

    @sessions.get("/search", response_model=ConversationSearchResponse)
    async def search_conversations(
        request: Request,
        query: str = Query(max_length=200),
        limit: int = Query(default=5, ge=1, le=50),
    ) -> ConversationSearchResponse:
        """Find the caller's saved conversations that mention a text."""
        caller_hash = _require_auth(request)

        def _search() -> ConversationSearchResponse:
            saved = control_plane.saved_sessions
            if saved is None:
                return ConversationSearchResponse(results=[])
            may_see = filter_for(control_plane, caller_hash)
            return ConversationSearchResponse(results=saved.search(query, limit, may_see))

        return await anyio.to_thread.run_sync(_search)
