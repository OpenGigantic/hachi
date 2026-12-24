"""How long a turn waits before it repeats a model call that failed."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

# The waits between the tries, in units of the first one. Providers count requests per
# minute, so the waits after a rate limit last a minute together.
_USUAL_WAITS = (1.0, 2.0)
_RATE_LIMIT_WAITS = (5.0, 15.0, 40.0)
# After a longer wait, the person is no longer there. A limit per day asks for hours.
_LONGEST_WAIT_SECONDS = 60.0


def plan_retry(exc: Exception, attempt: int, first_wait: float) -> float | None:
    """Return the seconds to wait before a call is repeated, or None to give up.

    Args:
        exc: Why the call failed. The caller has checked that repeating it can help.
        attempt: How often the call was tried, from 1 on.
        first_wait: The seconds to wait after the first failure.
    """
    waits = _RATE_LIMIT_WAITS if _is_rate_limit(exc) else _USUAL_WAITS
    asked = _read_retry_after(exc)
    if attempt > len(waits) or (asked or 0.0) > _LONGEST_WAIT_SECONDS:
        return None
    if asked is not None and attempt == 1:
        return max(asked, first_wait)
    # Some providers ask for a second each time, for as long as the limit lasts.
    return max(asked or 0.0, first_wait * waits[attempt - 1])


def describe_retry(exc: Exception, attempt: int, wait: float) -> dict[str, Any]:
    """Return what the event about a repeated call tells the interfaces."""
    return {
        "attempt": attempt,
        "error": str(exc),
        "wait_seconds": wait,
        "rate_limited": _is_rate_limit(exc),
    }


def _is_rate_limit(exc: Exception) -> bool:
    """Return whether the provider refused a call because there were too many.

    An account without credit gets the same status from OpenAI, and waiting doesn't help it.
    """
    response = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    return status == 429 and "insufficient_quota" not in getattr(response, "text", "")


def _read_retry_after(exc: Exception) -> float | None:
    """Return how many seconds the provider asks to wait, if it says so."""
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    value = str(headers.get("retry-after", "")).strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            until = parsedate_to_datetime(value)
        except ValueError:
            return None
        seconds = (until.astimezone(UTC) - datetime.now(UTC)).total_seconds()
    return max(0.0, seconds) if math.isfinite(seconds) else None
