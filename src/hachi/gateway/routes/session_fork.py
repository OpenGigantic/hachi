"""The route that forks a saved conversation into a new independent session."""

from __future__ import annotations

from collections.abc import Callable

import anyio
from fastapi import APIRouter, HTTPException, Request

from hachi.core.sessions import SessionForkError, fork_session
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.sessions import SessionForkRequest, SessionForkResponse
from hachi.gateway.session_view import SessionView
from hachi.gateway.shared_services import resolve_session_store


def add_fork_route(
    sessions: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add ``POST /sessions/{session_id}/fork``."""

    @sessions.post("/{session_id}/fork", response_model=SessionForkResponse)
    async def fork_conversation(
        session_id: str,
        payload: SessionForkRequest,
        request: Request,
    ) -> SessionForkResponse:
        """Clone a session's history up to a turn into a new independent session."""
        caller_hash = _require_auth(request)
        store = resolve_session_store()
        if store is None:
            raise HTTPException(status_code=503, detail="session store unavailable")

        def _fork() -> SessionForkResponse:
            view = SessionView(control_plane, session_id, caller_hash)
            target = view.target()
            _check_session_ownership(target, caller_hash)
            saved_sessions = control_plane.saved_sessions
            saved = saved_sessions.find(session_id, caller_hash) if saved_sessions else None
            saved_id = saved.saved_id if saved is not None else target

            try:
                forked = fork_session(
                    store,
                    saved_id,
                    up_to_turn_id=payload.up_to_turn_id,
                    owner_token_hash=caller_hash,
                    title=payload.title,
                )
            except SessionForkError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc

            if caller_hash is not None:
                control_plane.set_session_owner(forked.session_id, caller_hash)

            return SessionForkResponse(
                session_id=forked.session_id,
                source_session_id=forked.source_session_id,
                title=forked.title,
                message_count=forked.message_count,
                turn_count=forked.turn_count,
            )

        return await anyio.to_thread.run_sync(_fork)
