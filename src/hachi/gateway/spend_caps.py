"""Tell which spending caps are in force, and which of them come from the environment."""

from __future__ import annotations

from dataclasses import dataclass

from hachi.core.config import InvalidCostCapError, LimitsSettings, resolve_enforced_caps


@dataclass(frozen=True, slots=True)
class CapsInForce:
    """The caps that a new conversation gets.

    Attributes:
        limits: The value of each cap, where None means that there is none.
        variables: For each cap that the environment sets, the name of the variable.
        notice: What is wrong with a variable, or None. The *limits* are then only the saved
            ones, and no conversation can start.
    """

    limits: LimitsSettings
    variables: dict[str, str]
    notice: str | None = None


def find_caps_in_force(saved: LimitsSettings) -> CapsInForce:
    """Return the caps in force for the *saved* ones, by the rule that conversations use."""
    try:
        limits = resolve_enforced_caps(saved.model_dump())
    except InvalidCostCapError as exc:
        return CapsInForce(saved, {}, f"{exc}. No conversation can start until you correct it.")
    variables = {
        name: f"HACHI_{name.upper()}"
        for name in LimitsSettings.model_fields
        if getattr(saved, name) is None and getattr(limits, name) is not None
    }
    return CapsInForce(limits, variables)
