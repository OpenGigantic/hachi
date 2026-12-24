"""What a failed model call says about waiting: a limit, an overload, or neither."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

# The statuses with which a provider says that it is too busy to answer.
_BUSY_STATUSES = frozenset({503, 529})
# The mark on an error after which Hachi doesn't repeat the call any more.
_GIVEN_UP = "hachi_gave_up"
# The mark on an error that the Anthropic SDK would have repeated by itself, but didn't.
_LEFT_TO_CALLER = "hachi_left_to_caller"


def read_status(exc: Exception) -> int | None:
    """Return the HTTP status that a provider answered with, or None without one."""
    response = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def read_retry_after(exc: Exception) -> float | None:
    """Return how many seconds the provider asks to wait, if it says so."""
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    if (milliseconds := _read_number(headers.get("retry-after-ms"))) is not None:
        return max(0.0, milliseconds / 1000)
    value = str(headers.get("retry-after", "")).strip()
    if (seconds := _read_number(value)) is None:
        try:
            until = parsedate_to_datetime(value)
        except ValueError:
            return None
        seconds = (until.astimezone(UTC) - datetime.now(UTC)).total_seconds()
    return max(0.0, seconds)


def is_rate_limit(exc: Exception) -> bool:
    """Return whether the provider refused a call because there were too many.

    An account without credit gets the same status from OpenAI, and waiting doesn't help it.
    """
    response = getattr(exc, "response", None)
    return read_status(exc) == 429 and "insufficient_quota" not in getattr(response, "text", "")


def is_limited_for_a_time(exc: Exception) -> bool:
    """Return whether the same provider may answer the call after a wait."""
    status = read_status(exc)
    if status == 429:
        return is_rate_limit(exc)
    return status in _BUSY_STATUSES or (status is not None and read_retry_after(exc) is not None)


def worth_waiting_for(errors: Sequence[Exception]) -> Exception:
    """Return the error that tells the caller of a fallback chain what to do.

    A model that is only limited for a time answers later, whatever is wrong with the others.
    """
    limited = [error for error in errors if is_limited_for_a_time(error)]
    if not limited:
        return errors[-1]
    return min(limited, key=lambda error: read_retry_after(error) or 0.0)


def give_up(exc: Exception) -> None:
    """Mark *exc* when the provider's wait is over for Hachi, so no one should start it again."""
    if is_rate_limit(exc) or read_retry_after(exc) is not None:
        setattr(exc, _GIVEN_UP, True)


def was_given_up(exc: BaseException) -> bool:
    """Return whether Hachi stopped waiting for the provider that *exc* came from."""
    return getattr(exc, _GIVEN_UP, False)


def leave_tries_to_caller(exc: Exception) -> None:
    """Mark *exc* when the SDK's own tries are missing, so the caller makes them too."""
    setattr(exc, _LEFT_TO_CALLER, True)


def were_tries_left(exc: Exception) -> bool:
    """Return whether the caller makes the tries of the SDK too.

    The SDK doesn't repeat a call whose error names a wait, because Hachi waits by itself.
    """
    return getattr(exc, _LEFT_TO_CALLER, False) or read_retry_after(exc) is not None


def _read_number(value: object) -> float | None:
    try:
        number = float(str(value))
    except ValueError:
        return None
    return number if math.isfinite(number) else None
