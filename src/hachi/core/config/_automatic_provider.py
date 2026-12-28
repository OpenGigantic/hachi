"""The provider that setup must keep, and the one it may choose without asking."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.config._first_start import has_chosen_provider, load_saved_settings
from hachi.core.config._onboarding import probe_provider_connection

if TYPE_CHECKING:
    from hachi.core.config._onboarding import OnboardingService
    from hachi.core.config._settings import ProviderSettings

# A server on this machine answers at once, and the start waits for it.
_OLLAMA_TIMEOUT_S = 2.0


def find_chosen_provider(service: OnboardingService) -> ProviderSettings | None:
    """Return the provider that setup must keep unless the user names another one.

    Args:
        service: Knows which setup steps ran.

    Returns:
        The provider as it is saved, or None when nobody chose one (BB-604).

    Raises:
        SettingsFileError: If the settings file can't be used.
    """
    state = service.resume_state()
    if not has_chosen_provider(
        service.paths, setup_tier=state.selected_tier, steps=state.completed_steps
    ):
        return None
    return load_saved_settings(service.paths).provider


def find_ready_provider(service: OnboardingService) -> dict[str, str] | None:
    """Return the provider that a start may choose by itself, or None.

    A key in the environment is a choice that the user made. An installed Ollama isn't one,
    so it counts only while its server answers, and with a model that it has (BB-443).

    Args:
        service: Finds the keys in the environment and the installed programs.

    Returns:
        The provider section of a setup plan.
    """
    found = service.best_provider_from_env()
    if found is None or found["kind"] != "ollama":
        return found
    probe = probe_provider_connection(
        kind="ollama", base_url=found["base_url"], timeout_s=_OLLAMA_TIMEOUT_S
    )
    # An embedding model can't chat, and Ollama lists it like every other model.
    models = [name for name in probe.models if "embed" not in name]
    if not models:
        return None
    default = found["model"]
    return {**found, "model": f"{default}:latest" if f"{default}:latest" in models else models[0]}
