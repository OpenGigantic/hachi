"""Dispatch verified inbound webhook deliveries to skills or durable runs."""

from __future__ import annotations

import contextlib
import fnmatch
import json
import logging
from typing import TYPE_CHECKING, Any

from hachi.core.agent import read_ending
from hachi.core.events import RuntimeEvent, now_iso
from hachi.core.runtime import waits
from hachi.core.runtime.resume import resume_run
from hachi.core.runtime.state import RunState, RunStatus, WaitKind
from hachi.core.runtime.store import RunStateStore
from hachi.core.security import guard_untrusted
from hachi.core.webhooks import (
    VerifiedWebhookDelivery,
    WebhookConflictError,
    WebhookNotFoundError,
    WebhookTrigger,
    WebhookValidationError,
)
from hachi.gateway.run_wakes import wake_job
from hachi.gateway.schemas.webhooks import WebhookDeliveryResponse
from hachi.gateway.shared_services import ProcessSharedServices, resolve_wake_job_queue

if TYPE_CHECKING:
    from hachi.gateway.control_plane import GatewayControlPlane

logger = logging.getLogger(__name__)


class WebhookDispatcher:
    """Routes verified webhook deliveries into Hachi skills or durable runs."""

    def __init__(self, control_plane: GatewayControlPlane) -> None:
        self._control_plane = control_plane

    def dispatch(
        self,
        trigger: WebhookTrigger,
        delivery: VerifiedWebhookDelivery,
    ) -> WebhookDeliveryResponse:
        """Execute the configured action for a verified webhook delivery."""
        if trigger.action_kind == "skill":
            return self._dispatch_skill(trigger, delivery)
        if trigger.action_kind == "wake_event":
            return self._dispatch_wake_event(trigger, delivery)
        return self._dispatch_wake_run(trigger, delivery)

    def _dispatch_skill(
        self,
        trigger: WebhookTrigger,
        delivery: VerifiedWebhookDelivery,
    ) -> WebhookDeliveryResponse:
        payload_json = json.dumps(delivery.payload, sort_keys=True)
        guarded_payload, _flagged = guard_untrusted(
            payload_json,
            source=f"webhook:{trigger.trigger_id} delivery:{delivery.delivery_id}",
        )
        header_parts: list[str] = []
        if trigger.skill_id:
            header_parts.append(
                f"Run skill `{trigger.skill_id}` for inbound webhook `{trigger.trigger_id}`."
            )
        if trigger.prompt_template:
            header_parts.append(trigger.prompt_template.strip())
        prompt = "\n\n".join([*header_parts, guarded_payload])
        session_key = f"webhook:{trigger.trigger_id}"
        result = self._control_plane.complete_chat(prompt, session_key=session_key)
        reply = read_ending(result["response"]).as_one_text()
        return WebhookDeliveryResponse(
            delivery_id=delivery.delivery_id,
            trigger_id=trigger.trigger_id,
            action_kind="skill",
            status="accepted",
            session_id=str(result.get("session_id") or session_key),
            reply=reply,
        )

    def _dispatch_wake_event(
        self,
        trigger: WebhookTrigger,
        delivery: VerifiedWebhookDelivery,
    ) -> WebhookDeliveryResponse:
        event_name = trigger.event_name or f"webhook.{trigger.trigger_id}"
        event_payload: dict[str, Any] = {
            "trigger_id": trigger.trigger_id,
            "delivery_id": delivery.delivery_id,
            "timestamp": delivery.timestamp,
            "payload": dict(delivery.payload),
        }
        registry = waits.get_wait_registry()
        matching_keys = _matching_event_keys(registry, event_name)
        woken_run_ids: list[str] = []
        result_payload: dict[str, Any] = {
            "reason": "webhook_event",
            "event_name": event_name,
            **event_payload,
        }
        for key in matching_keys:
            woken_run_ids.extend(registry.resolve_all(key, result_payload))

        if woken_run_ids:
            with contextlib.closing(RunStateStore()) as store:
                for run_id in woken_run_ids:
                    run = store.get(run_id)
                    if run is None or run.status != RunStatus.WAITING:
                        continue
                    self._enqueue_or_resume(run, result_payload)

        shared = ProcessSharedServices.instance()
        if shared is not None and shared.event_bus is not None:
            shared.event_bus.emit(
                RuntimeEvent(name=event_name, timestamp=now_iso(), payload=event_payload)
            )

        return WebhookDeliveryResponse(
            delivery_id=delivery.delivery_id,
            trigger_id=trigger.trigger_id,
            action_kind="wake_event",
            status="woken" if woken_run_ids else "no_matching_runs",
            woken_run_ids=woken_run_ids,
        )

    def _dispatch_wake_run(
        self,
        trigger: WebhookTrigger,
        delivery: VerifiedWebhookDelivery,
    ) -> WebhookDeliveryResponse:
        payload_run_id = delivery.payload.get("run_id")
        target_run_id = trigger.run_id or (
            payload_run_id.strip() if isinstance(payload_run_id, str) else ""
        )
        if not target_run_id:
            raise WebhookValidationError(
                "wake_run trigger requires run_id on the trigger or in the webhook JSON payload."
            )

        with contextlib.closing(RunStateStore()) as store:
            run = store.get(target_run_id)
        if run is None:
            raise WebhookNotFoundError(f"Run {target_run_id!r} not found.")
        if run.status != RunStatus.WAITING:
            raise WebhookConflictError(
                f"Run {target_run_id!r} is in status {run.status.value!r}, not 'waiting'."
            )

        waits.get_wait_registry().disarm(target_run_id)
        result_payload: dict[str, Any] = {
            "reason": "webhook_run_wake",
            "trigger_id": trigger.trigger_id,
            "delivery_id": delivery.delivery_id,
            "timestamp": delivery.timestamp,
            "payload": dict(delivery.payload),
        }
        self._enqueue_or_resume(run, result_payload)
        return WebhookDeliveryResponse(
            delivery_id=delivery.delivery_id,
            trigger_id=trigger.trigger_id,
            action_kind="wake_run",
            status="woken",
            woken_run_ids=[target_run_id],
        )

    def _enqueue_or_resume(self, run: RunState, result_payload: dict[str, Any]) -> None:
        job = wake_job(run, result_payload)
        job_queue = resolve_wake_job_queue(self._control_plane)
        if job_queue is not None:
            job_queue.enqueue(job)
            return
        retry = [item for item in [job.payload.get("retry_of")] if isinstance(item, str) and item]
        resume_run(run.run_id, result_payload, *retry)


def _matching_event_keys(registry: waits.WaitConditionRegistry, event_name: str) -> list[str]:
    keys: list[str] = []
    for key, run_id in registry.list_armed():
        if key in keys:
            continue
        condition = registry.get_condition(run_id)
        if condition is None or condition.kind is not WaitKind.EVENT:
            continue
        if fnmatch.fnmatchcase(event_name, key):
            keys.append(key)
    return keys
