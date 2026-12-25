"""The one rule for which numbers can be a spending cap, for every way to set one."""

from __future__ import annotations

import math

from hachi.core.errors import ConfigError


class InvalidCostCapError(ConfigError, ValueError):
    """A spending cap isn't a number that Hachi can enforce."""


def parse_cost_cap(value: float | str, setting: str) -> float:
    """Return a cost cap in USD, where 0 means no cap.

    No amount of spending crosses a cap of infinity or NaN, so accepting one would
    leave the user without the cap they asked for (BB-1348).

    Args:
        value: What the user entered.
        setting: The name of the setting, for the error message.

    Raises:
        InvalidCostCapError: *value* isn't a finite number of zero or more.
    """
    try:
        cap = float(value)
    except (TypeError, ValueError, OverflowError):
        cap = math.nan
    if not math.isfinite(cap) or cap < 0:
        raise InvalidCostCapError(
            f"{setting} must be a finite number, 0 or more (0 means no cap)", http_status=400
        )
    return cap


def parse_token_cap(value: int | str, setting: str) -> int:
    """Return a cap in tokens, where 0 means no cap.

    Args:
        value: What the user entered.
        setting: The name of the setting, for the error message.

    Raises:
        InvalidCostCapError: *value* isn't a whole number of zero or more.
    """
    try:
        cap = int(value)
    except (TypeError, ValueError):
        cap = -1
    if cap < 0:
        raise InvalidCostCapError(
            f"{setting} must be a whole number, 0 or more (0 means no cap)", http_status=400
        )
    return cap
