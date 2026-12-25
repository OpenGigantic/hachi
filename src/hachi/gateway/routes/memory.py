"""The ``/memory`` routes: list and recall memory, and add or delete a fact."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import anyio
from fastapi import APIRouter, Query, params

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.memory import MemoryFactAddRequest


def build_memory_router(
    control_plane: GatewayControlPlane, protected_dependencies: Sequence[params.Depends]
) -> APIRouter:
    """Build the memory router, with its handlers bound to what create_gateway_app passes in."""
    memory_router = APIRouter(
        prefix="/memory", tags=["memory"], dependencies=protected_dependencies
    )

    @memory_router.get("")
    async def get_memory() -> Any:
        """Return grouped memory facts, blocked items, and proposed changes."""
        return await anyio.to_thread.run_sync(control_plane.memory)

    @memory_router.get("/recall")
    async def get_memory_recall(
        query: str = Query(..., min_length=1),
        top_k: int = Query(default=8, ge=1, le=50),
    ) -> Any:
        """Return semantic memory recall hits for the given query."""
        return await anyio.to_thread.run_sync(
            lambda: control_plane.memory_recall(query=query, top_k=top_k)
        )

    @memory_router.post("/facts")
    async def post_memory_fact(payload: MemoryFactAddRequest) -> Any:
        """Add a fact to a memory group.

        Body: ``{"group": "user_profile", "text": "..."}``
        Returns: ``{"id": "<fact_id>"}``
        """
        return await anyio.to_thread.run_sync(
            lambda: control_plane.add_memory_fact(group=payload.group, text=payload.text)
        )

    @memory_router.delete("/facts/{fact_id:path}")
    async def delete_memory_fact(fact_id: str) -> Any:
        """Delete a fact from long-term memory by its id.

        Returns: ``{"ok": true}``
        """
        return await anyio.to_thread.run_sync(
            lambda: control_plane.delete_memory_fact(fact_id=fact_id)
        )

    return memory_router
