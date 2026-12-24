"""Response models for the ``/spend`` routes."""

from __future__ import annotations

from pydantic import BaseModel

from hachi.core.config import LimitsSettings


class DailySpendResponse(BaseModel):
    """Today's spending and the caps in force for new conversations.

    Attributes:
        spent_usd: What Hachi spent today, by the UTC date.
        daily_cap_usd: The cap for one day, or None without one.
        task_cap_usd: The cap for one task, or None without one.
        date: Today's UTC date in ISO format.
        caps: Every cap in force, by its name in ``[limits]``.
        cap_variables: The environment variable behind each cap that the settings don't have.
        caps_notice: Why a variable can't be used, or None.
    """

    spent_usd: float
    daily_cap_usd: float | None
    task_cap_usd: float | None
    date: str
    caps: LimitsSettings
    cap_variables: dict[str, str]
    caps_notice: str | None
