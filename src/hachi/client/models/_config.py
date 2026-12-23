"""Cockpit models for the gateway config, the model list, and onboarding state."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from hachi.core.config import DEFAULT_MODEL


@dataclass(frozen=True, slots=True)
class SpendLimits:
    """The spend limits the user saved. ``None`` means that limit isn't set."""

    daily_cap_usd: float | None
    per_task_cap_usd: float | None
    max_turn_tokens: int | None

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> SpendLimits:
        # The gateway reports an unset limit as null, or leaves the key out.
        return cls(
            daily_cap_usd=d.get("daily_cap_usd") or None,
            per_task_cap_usd=d.get("per_task_cap_usd") or None,
            max_turn_tokens=d.get("max_turn_tokens") or None,
        )


@dataclass(frozen=True, slots=True)
class ConfigSnapshot:
    """Effective gateway config (GET /config + GET /models)."""

    provider_kind: str
    model: str
    tier: str  # "sandbox" | "guided" | "unrestricted"
    safety: str  # "guarded" | "standard" | "open"
    enable_session_history: bool | None  # None until the gateway has reported it
    enable_semantic_memory: bool | None
    limits: SpendLimits | None  # None until the gateway has reported them
    tier_notice: str | None = None  # why the tier isn't the saved one, or can't be known
    asks_before_sending: bool = False  # in every tier, because of a setting

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> ConfigSnapshot:
        prov = d.get("provider") or {}
        perms = d.get("permissions") or {}
        mem = d.get("memory") or {}
        limits = d.get("limits")
        tier = perms.get("tier") or "guided"
        tier_to_safety = {"sandbox": "guarded", "unrestricted": "open"}
        safety = tier_to_safety.get(tier, "standard")
        return cls(
            provider_kind=prov.get("kind") or "anthropic",
            model=prov.get("model") or DEFAULT_MODEL,
            tier=tier,
            safety=safety,
            enable_session_history=bool(mem.get("enable_session_history", True)),
            enable_semantic_memory=bool(mem.get("enable_semantic_memory", True)),
            limits=SpendLimits.from_api(limits) if limits else None,
            tier_notice=perms.get("tier_notice") or None,
            asks_before_sending=(perms.get("ask_before") or {}).get("network_egress") is True,
        )


@dataclass(frozen=True, slots=True)
class ModelInfo:
    """Available model (GET /models)."""

    id: str
    label: str
    provider: str
    recommended: bool

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> ModelInfo:
        return cls(
            id=d.get("id") or "",
            label=d.get("label") or d.get("id") or "",
            provider=d.get("provider") or "",
            recommended=bool(d.get("recommended", False)),
        )


@dataclass(frozen=True, slots=True)
class SetupState:
    """Onboarding state (GET /setup)."""

    setup_version: int
    selected_tier: str
    completed_steps: tuple[str, ...]
    needs_setup: bool
    anthropic_env: bool

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> SetupState:
        state = d.get("state") or {}
        env = d.get("environment") or {}
        return cls(
            setup_version=state.get("setup_version") or 0,
            selected_tier=state.get("selected_tier") or "",
            completed_steps=tuple(state.get("completed_steps") or []),
            needs_setup=bool(d.get("needs_setup", False)),
            anthropic_env=bool(env.get("anthropic_env", False)),
        )
