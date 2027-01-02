"""Request and response schemas for the ``/webhooks`` routes."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

WebhookActionKind = Literal["skill", "wake_event", "wake_run"]


class CreateWebhookTriggerRequest(BaseModel):
    """Request body for ``POST /webhooks/triggers``."""

    model_config = ConfigDict(extra="forbid")

    trigger_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Lowercase slug identifying this webhook trigger.",
    )
    name: str = Field(..., min_length=1, max_length=120, description="Human-readable trigger name.")
    action_kind: WebhookActionKind = Field(
        ...,
        description="Target action: run a skill, emit a wake event, or wake a specific run.",
    )
    skill_id: str | None = Field(
        default=None, description="Skill identifier invoked when action_kind is 'skill'."
    )
    event_name: str | None = Field(
        default=None, description="Event name emitted when action_kind is 'wake_event'."
    )
    run_id: str | None = Field(
        default=None, description="Optional fixed run_id for 'wake_run' triggers."
    )
    prompt_template: str | None = Field(
        default=None, description="Optional instruction prefix for 'skill' triggers."
    )
    enabled: bool = Field(default=True, description="Whether inbound deliveries are accepted.")


class WebhookTriggerResponse(BaseModel):
    """Public metadata for one registered webhook trigger (no signing secret)."""

    trigger_id: str
    name: str
    action_kind: WebhookActionKind
    skill_id: str | None = None
    event_name: str | None = None
    run_id: str | None = None
    prompt_template: str | None = None
    enabled: bool
    created_at: str


class WebhookTriggerCreatedResponse(BaseModel):
    """Response for ``POST /webhooks/triggers`` returning the signing secret once."""

    trigger: WebhookTriggerResponse
    signing_secret: str = Field(
        ..., description="HMAC-SHA256 signing secret returned once at creation time."
    )


class WebhookTriggerListResponse(BaseModel):
    """Response for ``GET /webhooks/triggers``."""

    triggers: list[WebhookTriggerResponse]


class WebhookSecretRotatedResponse(BaseModel):
    """Response for ``POST /webhooks/triggers/{trigger_id}/rotate-secret``."""

    trigger_id: str
    signing_secret: str = Field(
        ..., description="Replacement HMAC-SHA256 signing secret returned once."
    )


class WebhookTriggerDeletedResponse(BaseModel):
    """Response for ``DELETE /webhooks/triggers/{trigger_id}``."""

    deleted: bool
    trigger_id: str


class WebhookDeliveryResponse(BaseModel):
    """Response for ``POST /webhooks/{trigger_id}``."""

    delivery_id: str
    trigger_id: str
    action_kind: WebhookActionKind
    status: Literal["accepted", "woken", "no_matching_runs"]
    session_id: str | None = None
    reply: str | None = None
    woken_run_ids: list[str] = Field(default_factory=list)
