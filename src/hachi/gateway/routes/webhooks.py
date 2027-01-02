"""The ``/webhooks`` routes: trigger management and HMAC-signed inbound deliveries."""

from __future__ import annotations

from collections.abc import Sequence

import anyio
from fastapi import APIRouter, FastAPI, Request, params

from hachi.core.security import RateLimiter
from hachi.core.webhooks import (
    WebhookRateLimitError,
    WebhookReplayCache,
    WebhookTrigger,
    WebhookTriggerStore,
    WebhookVerifier,
)
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.webhooks import (
    CreateWebhookTriggerRequest,
    WebhookDeliveryResponse,
    WebhookSecretRotatedResponse,
    WebhookTriggerCreatedResponse,
    WebhookTriggerDeletedResponse,
    WebhookTriggerListResponse,
    WebhookTriggerResponse,
)
from hachi.gateway.webhooks import WebhookDispatcher


def _trigger_to_response(trigger: WebhookTrigger) -> WebhookTriggerResponse:
    return WebhookTriggerResponse(
        trigger_id=trigger.trigger_id,
        name=trigger.name,
        action_kind=trigger.action_kind,
        skill_id=trigger.skill_id,
        event_name=trigger.event_name,
        run_id=trigger.run_id,
        prompt_template=trigger.prompt_template,
        enabled=trigger.enabled,
        created_at=trigger.created_at,
    )


def build_webhooks_admin_router(
    trigger_store: WebhookTriggerStore,
    protected_dependencies: Sequence[params.Depends],
) -> APIRouter:
    """Build bearer-protected routes for managing inbound webhook triggers."""
    router = APIRouter(
        prefix="/webhooks/triggers",
        tags=["webhooks"],
        dependencies=protected_dependencies,
    )

    @router.get("", summary="List configured inbound webhook triggers")
    async def list_webhook_triggers() -> WebhookTriggerListResponse:
        triggers = await anyio.to_thread.run_sync(trigger_store.list_triggers)
        return WebhookTriggerListResponse(
            triggers=[_trigger_to_response(item) for item in triggers]
        )

    @router.post("", status_code=201, summary="Create a signed inbound webhook trigger")
    async def create_webhook_trigger(
        body: CreateWebhookTriggerRequest,
    ) -> WebhookTriggerCreatedResponse:
        trigger = WebhookTrigger(
            trigger_id=body.trigger_id,
            name=body.name,
            action_kind=body.action_kind,
            skill_id=body.skill_id,
            event_name=body.event_name,
            run_id=body.run_id,
            prompt_template=body.prompt_template,
            enabled=body.enabled,
        )
        created, signing_secret = await anyio.to_thread.run_sync(
            trigger_store.create_trigger, trigger
        )
        return WebhookTriggerCreatedResponse(
            trigger=_trigger_to_response(created),
            signing_secret=signing_secret,
        )

    @router.get("/{trigger_id}", summary="Get metadata for one webhook trigger")
    async def get_webhook_trigger(trigger_id: str) -> WebhookTriggerResponse:
        from hachi.core.webhooks import WebhookNotFoundError

        trigger = await anyio.to_thread.run_sync(trigger_store.get_trigger, trigger_id)
        if trigger is None:
            raise WebhookNotFoundError(f"Webhook trigger {trigger_id!r} not found.")
        return _trigger_to_response(trigger)

    @router.post(
        "/{trigger_id}/rotate-secret",
        summary="Rotate the HMAC signing secret for a webhook trigger",
    )
    async def rotate_webhook_secret(trigger_id: str) -> WebhookSecretRotatedResponse:
        signing_secret = await anyio.to_thread.run_sync(trigger_store.rotate_secret, trigger_id)
        return WebhookSecretRotatedResponse(
            trigger_id=trigger_id,
            signing_secret=signing_secret,
        )

    @router.delete("/{trigger_id}", summary="Delete a webhook trigger and its secret")
    async def delete_webhook_trigger(trigger_id: str) -> WebhookTriggerDeletedResponse:
        await anyio.to_thread.run_sync(trigger_store.delete_trigger, trigger_id)
        return WebhookTriggerDeletedResponse(deleted=True, trigger_id=trigger_id)

    return router


def build_webhooks_inbound_router(
    control_plane: GatewayControlPlane,
    trigger_store: WebhookTriggerStore,
    replay_cache: WebhookReplayCache,
    rate_limiter: RateLimiter,
) -> APIRouter:
    """Build the HMAC-authenticated inbound delivery route (no bearer token required)."""
    # Inbound webhook deliveries authenticate with per-trigger HMAC-SHA256 signatures
    # plus timestamp skew and delivery-id replay protection rather than the gateway
    # bearer token, so external services never hold a gateway admin credential.
    router = APIRouter(prefix="/webhooks", tags=["webhooks"])
    dispatcher = WebhookDispatcher(control_plane)
    verifier = WebhookVerifier(trigger_store, replay_cache)

    @router.post("/{trigger_id}", summary="Deliver a signed inbound webhook event")
    async def receive_webhook(trigger_id: str, request: Request) -> WebhookDeliveryResponse:
        client_ip = (request.client.host if request.client else "unknown") or "unknown"
        if not rate_limiter.allow(f"webhook:{trigger_id}:{client_ip}"):
            raise WebhookRateLimitError("Webhook rate limit exceeded; slow down.")

        raw_body = await request.body()
        headers = dict(request.headers)

        def _verify_and_dispatch() -> WebhookDeliveryResponse:
            trigger, delivery = verifier.verify(trigger_id, headers, raw_body)
            return dispatcher.dispatch(trigger, delivery)

        return await anyio.to_thread.run_sync(_verify_and_dispatch)

    return router


def register_webhook_routes(
    app: FastAPI,
    control_plane: GatewayControlPlane,
    protected_dependencies: Sequence[params.Depends],
    *,
    trigger_store: WebhookTriggerStore | None = None,
    replay_cache: WebhookReplayCache | None = None,
) -> None:
    """Attach both webhook trigger management and signed inbound delivery routers."""
    store = trigger_store or WebhookTriggerStore()
    cache = replay_cache or WebhookReplayCache()
    limiter = RateLimiter(max_requests=60, window_seconds=60.0)
    app.include_router(build_webhooks_admin_router(store, protected_dependencies))
    app.include_router(build_webhooks_inbound_router(control_plane, store, cache, limiter))
