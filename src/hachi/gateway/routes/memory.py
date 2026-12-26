"""The ``/memory`` routes: list and recall memory, and add or delete a fact."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import anyio
from fastapi import APIRouter, Query, Request, params

from hachi.core.runtime.forgetting import (
    SourceMessage,
    erase_forgotten,
    find_sources,
    open_stores,
    read_forgotten,
)
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.memory import (
    ErasedMessages,
    MemoryFactAddRequest,
    SourceMessageItem,
    SourceMessageList,
)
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
        messages still have their text. ``unfound_messages`` is added if some were edited
        before Hachi noted which entry of the interaction log holds them.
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

    _add_message_routes(memory_router, control_plane, require_auth)
    return memory_router


def _add_message_routes(
    memory_router: APIRouter,
    control_plane: GatewayControlPlane,
    require_auth: Callable[[Request], str | None],
) -> None:
    """Add the routes for the messages behind facts, and those that Hachi no longer uses."""

    def _show(messages: list[SourceMessage], caller_hash: str | None) -> SourceMessageList:
        items = []
        for message in messages:
            view = SessionView(control_plane, message.session_id, caller_hash)
            text = message.text if view.may_read() else None
            items.append(
                SourceMessageItem(session_id=message.session_id, said_at=message.said_at, text=text)
            )
        return SourceMessageList(items=items)

    @memory_router.get("/facts/{fact_id:path}/sources")
    async def get_fact_sources(fact_id: str, request: Request) -> SourceMessageList:
        """Return the messages that taught Hachi a fact, oldest first.

        The list is empty when that isn't known, as for a fact that a person added here. The
        text of a message in another caller's conversation is null.
        """
        caller_hash = require_auth(request)

        def _read() -> SourceMessageList:
            with open_stores() as stores:
                return _show(find_sources(stores, fact_id), caller_hash)

        return await anyio.to_thread.run_sync(_read)

    @memory_router.get("/forgotten")
    async def get_forgotten_messages(request: Request) -> SourceMessageList:
        """Return the messages that Hachi no longer uses but whose text is still there."""
        caller_hash = require_auth(request)

        def _read() -> SourceMessageList:
            with open_stores() as stores:
                return _show(read_forgotten(stores), caller_hash)

        return await anyio.to_thread.run_sync(_read)

    @memory_router.delete("/forgotten")
    async def erase_forgotten_messages(request: Request) -> ErasedMessages:
        """Erase the text of those messages and of the answers to them, for good.

        Messages in another caller's conversations stay.
        """
        caller_hash = require_auth(request)

        def _may_erase_in(session_id: str) -> bool:
            return SessionView(control_plane, session_id, caller_hash).may_read()

        def _erase() -> ErasedMessages:
            with open_stores() as stores:
                return ErasedMessages(erased=erase_forgotten(stores, _may_erase_in))

        return await anyio.to_thread.run_sync(_erase)
