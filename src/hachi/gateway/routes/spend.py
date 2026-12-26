"""The ``/spend`` routes: per-turn spend for a session and the daily ledger."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import anyio
from fastapi import APIRouter, Depends, Query, Request, params

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.readable_settings import require_readable_settings
from hachi.gateway.saved_sessions import unknown_session
from hachi.gateway.schemas.spend import DailySpendResponse
from hachi.gateway.session_view import SessionView


def build_spend_router(
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
    _check_session_ownership: Callable[[str, str | None], None],
) -> APIRouter:
    """Build the spend router, with its handlers bound to what create_gateway_app passes in."""
    spend_router = APIRouter(tags=["spend"], dependencies=protected_dependencies)

    @spend_router.get("/spend")
    async def get_spend(request: Request, session_id: str | None = Query(default=None)) -> Any:
        """Return per-turn token/cost rows, compaction events, and model totals.

        With ``session_id``, they are those of one session that the caller may use, by either
        of its ids. Without it, they are those of the session that was opened last.
        """
        caller_hash = _require_auth(request)

        def _read_spend() -> object:
            if session_id:
                view = SessionView(control_plane, session_id, caller_hash)
                _check_session_ownership(view.target(), caller_hash)
                if not view.exists():
                    raise unknown_session(session_id)
            return control_plane.spend(session_id=session_id)

        return await anyio.to_thread.run_sync(_read_spend)

    @spend_router.get(
        "/spend/daily",
        response_model=DailySpendResponse,
        dependencies=[Depends(require_readable_settings)],
    )
    async def get_spend_daily() -> Any:
        """Return today's accumulated spend from the daily ledger plus the caps in force."""
        return await anyio.to_thread.run_sync(control_plane.spend_daily)

    return spend_router
