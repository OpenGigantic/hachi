"""How long a turn waits before it repeats a model call that failed."""

from __future__ import annotations

from typing import Any

from hachi.core.llm import (
    give_up,
    is_rate_limit,
    read_retry_after,
    seconds_left,
    were_tries_left,
)

# The waits between the tries, in units of the first one. Providers count requests per
# minute, so the waits after a rate limit last a minute together.
_USUAL_WAITS = (1.0, 2.0)
_RATE_LIMIT_WAITS = (5.0, 15.0, 40.0)
# For another status, such as the one of an overloaded server, when the Anthropic SDK doesn't
# repeat the call by itself. These are as many tries as both make together.
_BUSY_WAITS = (1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 2.0, 2.0)
# After a longer wait, the person is no longer there. A limit per day asks for hours.
_LONGEST_WAIT_SECONDS = 60.0
# The most that the waits of one call take together, with room for what a provider rounds up.
_ALL_WAITS_SECONDS = 65.0


def plan_retry(exc: Exception, attempt: int, first_wait: float, waited: float) -> float | None:
    """Return the seconds to wait before a call is repeated, or None to give up.

    It gives up when the wait doesn't fit in what is left of the turn's time, so the turn
    ends with the provider's error instead of saying only that the time is up.

    Args:
        exc: Why the call failed. The caller has checked that repeating it can help.
        attempt: How often the call was tried, from 1 on.
        first_wait: The seconds to wait after the first failure.
        waited: The seconds that the waits of this call have taken so far.
    """
    wait = _choose_wait(exc, attempt, first_wait, waited)
    if wait is None or waited + wait > _ALL_WAITS_SECONDS or wait >= seconds_left():
        give_up(exc)
        return None
    return wait


def describe_retry(exc: Exception, attempt: int, wait: float) -> dict[str, Any]:
    """Return what the event about a repeated call tells the interfaces."""
    return {
        "attempt": attempt,
        "error": str(exc),
        "wait_seconds": wait,
        "rate_limited": is_rate_limit(exc),
    }


def _choose_wait(exc: Exception, attempt: int, first_wait: float, waited: float) -> float | None:
    asked = read_retry_after(exc)
    waits: tuple[float, ...]
    if is_rate_limit(exc):
        if (asked or 0.0) > _LONGEST_WAIT_SECONDS:
            return None
        waits = _RATE_LIMIT_WAITS
    else:
        waits = _BUSY_WAITS if were_tries_left(exc) else _USUAL_WAITS
        # An overloaded server is often back much sooner than such a header says.
        if asked is not None and asked > _LONGEST_WAIT_SECONDS:
            asked = 0.0
    if attempt > len(waits):
        return None
    if asked is not None and attempt == 1:
        return max(asked, first_wait)
    own = min(first_wait * waits[attempt - 1], _ALL_WAITS_SECONDS - waited)
    # Some providers ask for a second each time, for as long as the limit lasts.
    return max(asked or 0.0, own)
