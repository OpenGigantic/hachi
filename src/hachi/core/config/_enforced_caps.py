"""The spending caps that a session enforces, from the settings and the environment."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.config._cost_caps import parse_cost_cap, parse_token_cap
from hachi.core.config._loader import read_env
from hachi.core.config._settings import LimitsSettings

if TYPE_CHECKING:
    from collections.abc import Mapping


def resolve_enforced_caps(limits: Mapping[str, object]) -> LimitsSettings:
    """Return the caps in *limits*, with the environment's cap for each one that isn't set.

    ``HACHI_MAX_TURN_TOKENS`` sets ``max_turn_tokens``, and the other caps follow the same
    pattern. A cap in the settings wins, even one of 0.

    Args:
        limits: The ``[limits]`` section of the settings.

    Raises:
        InvalidCostCapError: A variable holds something that can't be a cap. Dropping it
            would leave the user without the cap they asked for (BB-373).
    """
    caps = LimitsSettings.model_validate(limits)
    for name in LimitsSettings.model_fields:
        variable = f"HACHI_{name.upper()}"
        value = read_env(variable, "").strip()
        if getattr(caps, name) is None and value:
            parse = parse_token_cap if name.endswith("_tokens") else parse_cost_cap
            setattr(caps, name, parse(value, f"The environment variable {variable}"))
    return caps
