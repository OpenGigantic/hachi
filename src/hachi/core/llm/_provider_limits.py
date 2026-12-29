"""What a failed model call says about waiting: a limit, an overload, or neither."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

# The statuses with which a provider says that it is too busy to answer.
_BUSY_STATUSES = frozenset({503, 529})
# The statuses, and words in an error without one, of a failure that is often over soon.
_PASSING_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
_PASSING_HINTS = ("overloaded", "rate limit", "timeout", "timed out", "temporarily", "connection")
# After a longer wait, the person is no longer there. A limit per day asks for hours.
_LONGEST_WAIT_SECONDS = 60.0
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
    headers = (
        getattr(getattr(exc, "response", None), "headers", None)
        or getattr(exc, "headers", None)
        or {}
    )
    if (milliseconds := _read_number(_header(headers, "retry-after-ms") or "")) is not None:
        return max(0.0, milliseconds / 1000)
    value = (_header(headers, "retry-after") or "").strip()
    if (seconds := _read_number(value)) is None:
        try:
            until = parsedate_to_datetime(value).astimezone(UTC)
        except (ValueError, OverflowError):  # The second one for a date after the year 9999.
            return None
        seconds = (until - datetime.now(UTC)).total_seconds()
    return max(0.0, seconds)


def _header(headers: object, name: str) -> str | None:
    """Return the value of *name* from case-insensitive or plain mapping headers."""
    if isinstance(headers, Mapping):
        for key, value in headers.items():
            if str(key).lower() == name and value is not None:
                return str(value)
        return None
    get = getattr(headers, "get", None)
    if callable(get):
        value = get(name)
        return None if value is None else str(value)
    return None


def read_wait(exc: Exception) -> float | None:
    """Return how many seconds to wait for the provider, as far as it says so.

    Returns:
        Infinity for a limit that lasts too long to wait for, and 0 for a server that names such
        a wait with another status, because it is often back much sooner. None if it names no
        wait, or if the account has no credit, which no short wait changes.
    """
    asked = read_retry_after(exc)
    is_limit = read_status(exc) == 429
    if asked is not None and asked > _LONGEST_WAIT_SECONDS:
        return math.inf if is_limit else 0.0
    return None if is_limit and not is_rate_limit(exc) else asked


def may_pass(exc: Exception) -> bool:
    """Return whether the same call may work soon, for any provider.

    An error without a status, such as one of the connection, is judged by its words.
    """
    if getattr(exc, "transient", None) is False:  # Such as a wait that ran out (BB-356).
        return False
    if (status := read_status(exc)) is not None:
        # The SDK repeats every server error, and leaves the ones that name a wait to the loop.
        return status in _PASSING_STATUSES or (status >= 500 and read_retry_after(exc) is not None)
    message = str(exc).lower()
    return any(hint in message for hint in _PASSING_HINTS)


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

    A model that is only limited or unwell for a time answers later, whatever is wrong with
    the others (BB-811). A limit that lasts too long to wait for comes after that, so it
    doesn't hide a failure that is often over soon (BB-822). An account without credit isn't
    such a failure (BB-843).
    """
    limited = [error for error in errors if is_limited_for_a_time(error)]
    limited.sort(key=lambda error: read_wait(error) or 0.0)
    if limited and read_wait(limited[0]) != math.inf:
        return limited[0]
    others = [error for error in reversed(errors) if error not in limited]
    passing = (error for error in others if may_pass(error) and read_status(error) != 429)
    return next(passing, limited[0] if limited else errors[-1])


def give_up(exc: Exception) -> None:
    """Mark *exc* when Hachi has waited for the provider, so no one should start it again."""
    if is_limited_for_a_time(exc) or read_retry_after(exc) is not None:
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
    return getattr(exc, _LEFT_TO_CALLER, False) or read_wait(exc) is not None


def _read_number(value: object) -> float | None:
    try:
        number = float(str(value))
    except ValueError:
        return None
    return number if math.isfinite(number) else None
