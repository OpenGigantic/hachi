"""The channel webhook route: accept an inbound message from a messaging channel."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import anyio
from fastapi import APIRouter, HTTPException, Request, params

from hachi.core.security import RateLimiter
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.inbound_messages import InboundMessages
from hachi.gateway.schemas.channels import ChannelInboundRequest, ChannelInboundResponse
from hachi.integrations.messaging.inbox import MessageInbox


def build_channels_router(
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
    channel_limiter: RateLimiter,
    channel_allowlist: set[str],
) -> APIRouter:
    """Build the channels router from what create_gateway_app passes in."""
    # Generic inbound webhook: any platform (Slack Events, Discord, Twilio SMS, a
    # custom form) can POST a message and reach the agent, with per-sender session
    # continuity. Bespoke adapters are optional sugar on top of this.
    channels_router = APIRouter(tags=["channels"], dependencies=protected_dependencies)
    inbound = InboundMessages(control_plane, MessageInbox("inbound"))

    @channels_router.post("/channels/{channel}/inbound")
    async def channel_inbound(
        channel: str, payload: ChannelInboundRequest, request: Request
    ) -> ChannelInboundResponse:
        # H6: resolve the caller's identity (the webhook's bearer token, not the
        # attacker-controlled sender_id) so the facade session for this
        # channel:sender key is stamped with a real owner.
        caller_hash = _require_auth(request)
        if not payload.text.strip():
            raise HTTPException(status_code=400, detail="text is required")
        sender = payload.sender_id
        # Optional allowlist accepts either a bare sender id or "channel:sender".
        if channel_allowlist and not (
            sender in channel_allowlist or f"{channel}:{sender}" in channel_allowlist
        ):
            raise HTTPException(status_code=403, detail="sender is not allowed")
        # Key the rate limiter on client IP (not user-supplied sender_id) so
        # an attacker cannot bypass limits by cycling through sender values.
        client_ip = (request.client.host if request.client else "unknown") or "unknown"
        rate_key = f"{channel}:{client_ip}"
        if not channel_limiter.allow(rate_key):
            raise HTTPException(status_code=429, detail="rate limit exceeded; slow down")
        # Full agent turn is synchronous; run it in a thread so the event loop stays free.
        return await anyio.to_thread.run_sync(inbound.answer, channel, payload, caller_hash)

    return channels_router
