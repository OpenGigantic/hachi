"""How long a turn waits before it repeats a model call that failed."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from hachi.core.llm import (
    give_up,
    is_rate_limit,
    leave_waits_to_caller,
    pause,
    read_wait,
    seconds_left,
    were_tries_left,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.llm import LLMResponse

# The waits between the tries, in units of the first one. Providers count requests per
# minute, so the waits after a rate limit last a minute together.
_USUAL_WAITS = (1.0, 2.0)
_RATE_LIMIT_WAITS = (5.0, 15.0, 40.0)
# For another status, such as the one of an overloaded server, when the Anthropic SDK doesn't
# repeat the call by itself. These are as many tries as both make together.
_BUSY_WAITS = (1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 2.0, 2.0)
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


def outlast_limit(ask: Callable[[], LLMResponse]) -> LLMResponse:
    """Repeat a call outside the loop while its provider is limited, with the waits of the loop.

    A Stop ends such a wait, and the SDK doesn't wait by itself (BB-813).

    Args:
        ask: Sends the call.

    Raises:
        Exception: The error of *ask*, when no wait helps, or when the waits get too long.
    """
    attempt, waited = 1, 0.0
    while True:
        try:
            with leave_waits_to_caller():
                return ask()
        except Exception as exc:
            wait = plan_retry(exc, attempt, 1.0, waited)
            if wait is None or not (is_rate_limit(exc) or read_wait(exc) is not None):
                raise
        pause(wait)
        attempt, waited = attempt + 1, waited + wait


def describe_retry(exc: Exception, attempt: int, wait: float) -> dict[str, Any]:
    """Return what the event about a repeated call tells the interfaces."""
    return {
        "attempt": attempt,
        "error": str(exc),
        "wait_seconds": wait,
        "rate_limited": is_rate_limit(exc),
    }


def _choose_wait(exc: Exception, attempt: int, first_wait: float, waited: float) -> float | None:
    asked = read_wait(exc)
    waits: tuple[float, ...] = _BUSY_WAITS if were_tries_left(exc) else _USUAL_WAITS
    if is_rate_limit(exc):
        waits = _RATE_LIMIT_WAITS
    if attempt > len(waits) or asked == math.inf:
        return None
    if asked is not None and attempt == 1:
        return max(asked, first_wait)
    own = min(first_wait * waits[attempt - 1], _ALL_WAITS_SECONDS - waited)
    # Some providers ask for a second each time, for as long as the limit lasts.
    return max(asked or 0.0, own)
