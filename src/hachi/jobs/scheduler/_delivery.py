"""Deliver a fired schedule's result to chat, a webhook, or the log."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import httpx

from hachi.core.security import pin_url_candidates, redact_outbound, validate_outbound_url

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hachi.core.security import ValidationResult
    from hachi.jobs.scheduler._schedule import Schedule

logger = logging.getLogger(__name__)

_MODES = ("chat", "webhook", "log")


def _post_pinned_webhook(
    url: str, validation: ValidationResult, payload: Mapping[str, object]
) -> httpx.Response:
    """POST *payload* to validated IPs in deterministic order."""
    last_exc: httpx.ConnectError | httpx.ConnectTimeout | None = None
    with httpx.Client(timeout=10.0, follow_redirects=False) as client:
        for pinned_url, pinned_headers, pinned_extensions in pin_url_candidates(url, validation):
            try:
                return client.post(
                    pinned_url,
                    json=payload,
                    headers=pinned_headers,
                    extensions=pinned_extensions,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_exc = exc
    if last_exc is not None:
        raise last_exc
    raise httpx.ConnectError(f"no validated IP candidates for {url}")


def check_delivery(deliver_to: str, webhook_url: str | None) -> None:
    """Refuse a delivery that would drop the result of each run.

    Args:
        deliver_to: The mode, as :func:`deliver_result` knows it.
        webhook_url: The address for the mode ``webhook``.

    Raises:
        ValueError: If the mode doesn't exist, or if a webhook has no usable address.
    """
    mode = deliver_to.lower()
    if mode not in _MODES:
        raise ValueError(f"a result goes to {', '.join(_MODES)}, and not to {deliver_to!r}")
    if mode == "webhook" and not (webhook_url or "").lower().startswith(("http://", "https://")):
        raise ValueError("a webhook needs an address that starts with http:// or https://")


def deliver_result(schedule: Schedule, result: str) -> None:
    """Deliver the result of a fired schedule per its ``deliver_to`` / ``webhook_url``.

    ``gateway/schedule_runs.py`` calls it with the reply of each run.

    Delivery modes
    ~~~~~~~~~~~~~~
    - ``deliver_to == "chat"``: no-op here; the result is already in the
      conversation of the run.
    - ``deliver_to == "webhook"``: POST a JSON body to ``schedule.webhook_url``
      with ``{"schedule_id": ..., "name": ..., "result": <redacted>}``.  Secrets
      in the result are redacted via :func:`hachi.core.security.redact_outbound`
      before transmission.  Uses :mod:`httpx` (already a project dependency) with a
      10 s timeout; errors are logged but not re-raised so one bad webhook does not
      kill other schedules.
    - ``deliver_to == "log"``: emit ``result`` at INFO level (useful for headless
      / CI deployments where chat is not available).
    - Any other value: logged as a warning and dropped.

    Outbound secret redaction is applied for ``webhook`` and ``log`` modes.

    Args:
        schedule: The :class:`Schedule` that just fired.
        result:   The text result produced by the agent task.
    """
    mode = (schedule.deliver_to or "chat").lower()

    if mode == "chat":
        # The run's agent saved the reply in its conversation; nothing to do.
        return

    if mode == "webhook":
        url = schedule.webhook_url
        if not url:
            logger.warning(
                "Schedule %s (%s) has deliver_to='webhook' but no webhook_url; dropping result.",
                schedule.schedule_id,
                schedule.name,
            )
            return

        # BB-53: apply the same SSRF guard the CLI path (`hachi schedule run-due`)
        # already uses before making any outbound request. A schedule's
        # webhook_url is user-configured, so it must be treated as untrusted.
        validation = validate_outbound_url(url)
        if not validation.ok:
            logger.warning(
                "deliver_result: webhook POST to %s blocked for schedule %s (%s)",
                url,
                schedule.schedule_id,
                validation.reason,
            )
            return

        safe_result, redacted_count = redact_outbound(result)
        if redacted_count:
            logger.info(
                "deliver_result: redacted %d secret(s) from schedule %s payload before POST",
                redacted_count,
                schedule.schedule_id,
            )
        payload = {
            "schedule_id": schedule.schedule_id,
            "name": schedule.name,
            "task": schedule.task,
            "result": safe_result,
        }
        try:
            resp = _post_pinned_webhook(url, validation, payload)
            resp.raise_for_status()
            logger.info(
                "deliver_result: webhook POST to %s succeeded (status %d) for schedule %s",
                url,
                resp.status_code,
                schedule.schedule_id,
            )
        except httpx.HTTPError as exc:
            logger.error(
                "deliver_result: webhook POST to %s failed for schedule %s: %s",
                url,
                schedule.schedule_id,
                exc,
            )
        except Exception:
            # A boundary: raising would leave the schedule due, so its task would run again.
            logger.exception(
                "deliver_result: webhook POST to %s failed for schedule %s on an unexpected error",
                url,
                schedule.schedule_id,
            )
        return

    if mode == "log":
        safe_result, _ = redact_outbound(result)
        logger.info(
            "Schedule %s (%s) result: %s",
            schedule.schedule_id,
            schedule.name,
            safe_result,
        )
        return

    logger.warning(
        "Schedule %s (%s) has unknown deliver_to=%r; result dropped.",
        schedule.schedule_id,
        schedule.name,
        schedule.deliver_to,
    )
