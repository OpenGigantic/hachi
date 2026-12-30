"""What the guided setup's steps share: the setup's inputs and the provider choice."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from rich.console import Console

from hachi.core.config import HachiPaths, OnboardingService, ProviderProbeResult


@dataclass(frozen=True, slots=True)
class _SetupInputs:
    """The inputs every step of one guided setup reads."""

    console: Console
    service: OnboardingService
    paths: HachiPaths
    detected: dict[str, Any]
    model: str | None
    yes: bool
    skip_verify: bool
    interactive_arrows: bool | None
    probe_fn: Callable[..., ProviderProbeResult]
    full_screen: bool = False
    """Whether the setup draws on a real terminal, one step at a time."""
    starting_hachi: bool = False
    """Whether the last screen leads into a session instead of asking where to go."""


@dataclass(frozen=True, slots=True)
class _ProviderChoice:
    """The provider kind the user chose, and what connecting to it starts from."""

    kind: str
    kept: Any
    """The provider from settings.toml the user chose to keep, or None."""
    custom_base_url: str | None
    model: str | None
    """The model for a custom server, or one that the running Ollama has. None: the default."""
