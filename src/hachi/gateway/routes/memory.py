"""The ``/memory`` routes: list and recall memory, and add or delete a fact."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import anyio
from fastapi import APIRouter, Query, Request, params

from hachi.core.runtime.forgetting import find_sources, open_stores
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.memory import FactSourceItem, FactSourceList, MemoryFactAddRequest
from hachi.gateway.session_view import SessionView


def build_memory_router(
    control_plane: GatewayControlPlane,
    require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
    check_session_ownership: Callable[[str, str | None], None],
) -> APIRouter:
    """Build the memory router, with its handlers bound to what create_gateway_app passes in."""
    memory_router = APIRouter(
        prefix="/memory", tags=["memory"], dependencies=protected_dependencies
    )

    @memory_router.get("")
    async def get_memory() -> Any:
        """Return grouped memory facts, blocked items, and proposed changes."""
        return control_plane.memory()

    @memory_router.get("/recall")
    async def get_memory_recall(
        query: str = Query(..., min_length=1),
        top_k: int = Query(default=8, ge=1, le=50),
    ) -> Any:
        """Return semantic memory recall hits for the given query."""
        return control_plane.memory_recall(query=query, top_k=top_k)

    @memory_router.post("/facts")
    async def post_memory_fact(payload: MemoryFactAddRequest) -> Any:
        """Add a fact to a memory group.

        Body: ``{"group": "user_profile", "text": "..."}``
        Returns: ``{"id": "<fact_id>"}``
        """
        return control_plane.add_memory_fact(group=payload.group, text=payload.text)

    @memory_router.get("/facts/{fact_id:path}/sources")
    async def get_fact_sources(fact_id: str, request: Request) -> FactSourceList:
        """Return the messages that taught Hachi a fact, oldest first.

        The list is empty when that isn't known, as for a fact that a person added here.
        """
        caller_hash = require_auth(request)

        def _read() -> FactSourceList:
            with open_stores() as stores:
                found = find_sources(stores, fact_id)
            items = [
                FactSourceItem(
                    session_id=source.session_id,
                    said_at=source.said_at,
                    text=source.text
                    if SessionView(control_plane, source.session_id, caller_hash).may_read()
                    else None,
                )
                for source in found
            ]
            return FactSourceList(items=items)

        return await anyio.to_thread.run_sync(_read)

    @memory_router.delete("/facts/{fact_id:path}")
    async def delete_memory_fact(
        fact_id: str, request: Request, *, erase_messages: bool = False
    ) -> Any:
        """Forget a fact, and stop using the messages that taught it.

        Args:
            fact_id: The fact's id.
            request: The request, for the caller's token.
            erase_messages: Also erase the text of those messages and of their answers. All
                of them must be in conversations that the caller may use.

        Returns: ``{"ok": true, "kept_messages": 1}``, where the second is how many of those
        messages still have their text.
        """
        caller_hash = require_auth(request)

        def _forget() -> dict[str, Any]:
            if erase_messages:
                with open_stores() as stores:
                    found = find_sources(stores, fact_id)
                for source in found:
                    view = SessionView(control_plane, source.session_id, caller_hash)
                    check_session_ownership(view.target(), caller_hash)
            return dict(control_plane.delete_memory_fact(fact_id, erase_messages=erase_messages))

        return await anyio.to_thread.run_sync(_forget)

    return memory_router
