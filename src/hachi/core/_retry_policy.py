"""Which failed calls to a provider are worth repeating, how often, and with what waits."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

# HTTP status codes / exception patterns that indicate a transient error worth retrying.
_TRANSIENT_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504, 529})

# Exception type names that are transient (matched by class name substring).
_TRANSIENT_EXCEPTION_NAMES: tuple[str, ...] = (
    "timeout",
    "Timeout",
    "RateLimitError",
    "APIConnectionError",
    "ConnectError",
    "ReadTimeout",
    "WriteTimeout",
    "PoolTimeout",
    "RemoteProtocolError",
    "InternalServerError",
    "OverloadedError",
    "ServiceUnavailable",
)


def is_transient(exc: BaseException) -> bool:
    """Return ``True`` when *exc* is likely a transient error worth retrying."""
    # BB-120: an exception may explicitly opt in/out of retry (e.g. a request that
    # reached the server but was unanswered must not be re-sent).
    flag = getattr(exc, "transient", None)
    if isinstance(flag, bool):
        return flag
    cls_name = type(exc).__name__
    for name in _TRANSIENT_EXCEPTION_NAMES:
        if name in cls_name:
            return True
    # httpx / anthropic SDK may embed the status code as an attribute.
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    if isinstance(status, int) and status in _TRANSIENT_STATUS_CODES:
        return True
    return False


class RetryPolicy(BaseModel):
    """Configures retry and circuit-breaker behavior.

    Args:
        max_attempts: Total number of attempts (1 = no retry).
        backoff_base_s: Base wait in seconds before the first retry; doubles each attempt.
        timeout_s: How long to wait for a model's server to start answering, in seconds.
            Default 60s.
        breaker_threshold: Consecutive failures before the breaker opens.
        breaker_cooldown_s: Seconds the breaker stays open before entering half-open.
    """

    model_config = ConfigDict(extra="ignore")

    max_attempts: int = 3
    backoff_base_s: float = 0.5
    timeout_s: float = 60.0
    breaker_threshold: int = 5
    breaker_cooldown_s: float = 30.0

    @classmethod
    def from_config(cls, config: Any) -> RetryPolicy:
        """Extract ``[routing.resilience]`` from a :class:`~hachi.core.config.ResolvedConfig`.

        Falls back to defaults when the section is absent.
        """
        try:
            routing = getattr(config, "routing", None)
            if routing is not None:
                res = getattr(routing, "resilience", None)
                if res is not None:
                    if isinstance(res, RetryPolicy):
                        return res
                    return cls.model_validate(res if isinstance(res, dict) else res.model_dump())
        except Exception:
            pass
        return cls()
