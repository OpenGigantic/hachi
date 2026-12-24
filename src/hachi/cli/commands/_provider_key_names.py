"""Tell which saved key a provider uses, for the commands that save one.

A key that the settings name for a provider belongs to its server and goes first (BB-383), so
a key saved under the usual name, such as ``OPENAI_API_KEY``, can be one that no chat uses.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.config import (
    ProviderSettings,
    SettingsFileError,
    default_api_key_env_for,
    load_effective_config,
)
from hachi.core.security import create_default_secret_store

if TYPE_CHECKING:
    from rich.console import Console


@dataclass(frozen=True, slots=True)
class _KeyName:
    provider: str
    usual: frozenset[str]
    named: str


def is_named_by_a_provider(name: str) -> bool:
    """Return whether the settings name *name* as the key of a provider."""
    return any(key.named == name for key in _read_key_names())


def print_other_keys(console: Console, name: str) -> None:
    """Print a sentence for each provider that uses another key than the one in *name*."""
    store = create_default_secret_store()
    for key in _read_key_names():
        if name in key.usual and name != key.named and store.get(key.named):
            note = (
                f"Chats with {key.provider} use another key, saved as {key.named}. "
                f"To replace that one: hachi set {key.named}=<your-key>"
            )
            console.print(note, style="yellow", markup=False, soft_wrap=True)


def _read_key_names() -> list[_KeyName]:
    try:
        config = load_effective_config()
    except SettingsFileError:
        return []  # Saving a key must work while the settings can't be read.
    providers = {"your main provider": config.provider}
    providers |= {f"the provider {name}": saved for name, saved in config.providers.items()}
    return [
        _KeyName(label, _usual_names(saved), saved.api_key_ref)
        for label, saved in providers.items()
        if saved.api_key_ref
    ]


def _usual_names(provider: ProviderSettings) -> frozenset[str]:
    names = (provider.api_key_env, default_api_key_env_for(provider.kind))
    return frozenset(name for name in names if name)
