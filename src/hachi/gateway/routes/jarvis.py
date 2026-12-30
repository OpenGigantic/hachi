"""FastAPI routes for summoning and configuring the macOS Jarvis companion binary."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator, Sequence

import anyio
from fastapi import APIRouter, params
from fastapi.responses import StreamingResponse

from hachi.gateway.jarvis_bridge import (
    get_jarvis_status,
    install_jarvis_binary,
    iter_install_events,
    iter_pull_model_events,
    request_jarvis_permissions,
    run_jarvis_preview,
)
from hachi.gateway.schemas.jarvis import (
    JarvisInstallRequest,
    JarvisInstallResponse,
    JarvisModelPullRequest,
    JarvisPermissionsRequest,
    JarvisPermissionsStatus,
    JarvisPreviewRequest,
    JarvisPreviewResponse,
    JarvisStatusResponse,
)

_DONE = object()


async def _stream_sync_events(events: Iterator[dict[str, object]]) -> AsyncIterator[str]:
    """Bridge a synchronous progress iterator into SSE lines without blocking the loop."""

    def _next_item() -> object:
        try:
            return next(events)
        except StopIteration:
            return _DONE

    while True:
        item = await anyio.to_thread.run_sync(_next_item)
        if item is _DONE:
            break
        yield f"data: {json.dumps(item)}\n\n"


def build_jarvis_router(
    protected_dependencies: Sequence[params.Depends],
) -> APIRouter:
    """Build the router for macOS Jarvis companion discovery, install, and onboarding."""
    router = APIRouter(prefix="/jarvis", tags=["jarvis"], dependencies=protected_dependencies)

    @router.get("/status", response_model=JarvisStatusResponse)
    async def jarvis_status() -> JarvisStatusResponse:
        return await anyio.to_thread.run_sync(get_jarvis_status)

    @router.post("/install", response_model=JarvisInstallResponse)
    async def jarvis_install(body: JarvisInstallRequest) -> JarvisInstallResponse:
        return await anyio.to_thread.run_sync(
            lambda: install_jarvis_binary(archive_url=body.archive_url, version=body.version)
        )

    @router.post("/install/stream")
    async def jarvis_install_stream(body: JarvisInstallRequest) -> StreamingResponse:
        iterator = iter_install_events(archive_url=body.archive_url, version=body.version)
        return StreamingResponse(
            _stream_sync_events(iterator),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/permissions", response_model=JarvisPermissionsStatus)
    async def jarvis_permissions(body: JarvisPermissionsRequest) -> JarvisPermissionsStatus:
        return await anyio.to_thread.run_sync(
            lambda: request_jarvis_permissions(
                request_prompt=body.request_prompt,
                open_settings=body.open_settings,
            )
        )

    @router.post("/models/pull/stream")
    async def jarvis_models_pull_stream(body: JarvisModelPullRequest) -> StreamingResponse:
        iterator = iter_pull_model_events(model_id=body.model_id)
        return StreamingResponse(
            _stream_sync_events(iterator),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/preview-hud", response_model=JarvisPreviewResponse)
    async def jarvis_preview_hud(body: JarvisPreviewRequest) -> JarvisPreviewResponse:
        return await anyio.to_thread.run_sync(lambda: run_jarvis_preview(seconds=body.seconds))

    return router
