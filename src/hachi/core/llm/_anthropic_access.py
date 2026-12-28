"""The key and address of an Anthropic provider, which can be a company's own server."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, get_args

from hachi.core.config import (
    ProviderKind,
    default_api_key_env_for,
    other_anthropic_address,
    sendable_key_variable,
    takes_anthropic_key,
)
from hachi.core.llm._saved_key import read_saved_key

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.security import SecretStore

_KIND = "anthropic"


@dataclass(frozen=True, slots=True)
class KeyNames:
    """Where the settings say a provider's key is.

    Attributes:
        api_key_ref: The name of a stored key.
        api_key_env: The name of an environment variable.
    """

    api_key_ref: str | None
    api_key_env: str | None


def resolve_anthropic_access(
    names: KeyNames,
    base_url: str | None,
    store: SecretStore | None,
    read_key: Callable[[str], str | None],
) -> tuple[str | None, str | None]:
    """Return the key, and the server's address when it isn't Anthropic's own.

    A key that the settings name wins over ``ANTHROPIC_API_KEY``, which only goes to the
    server it belongs to (BB-1434).

    Args:
        names: The names from the settings.
        base_url: The address from the settings.
        store: Where setup saved keys, if there is a store.
        read_key: Reads a key from a variable.
    """
    address = other_anthropic_address(base_url)
    is_own = takes_anthropic_key(address)
    vendor_variable = default_api_key_env_for(_KIND)
    variable = sendable_key_variable(
        vendor_variable, names.api_key_env, names.api_key_ref, is_own_address=is_own
    )
    stored = store.get(names.api_key_ref) if names.api_key_ref and store else None
    key = stored or read_key(variable)
    # A name left from another provider must not replace the right key (BB-331).
    others = {default_api_key_env_for(kind) for kind in get_args(ProviderKind) if kind != _KIND}
    if is_own and (not key or others & {names.api_key_ref, names.api_key_env}):
        saved = read_saved_key(_KIND, vendor_variable, store)
        key = read_key(vendor_variable) or saved or key
    return key, address


def require_own_key(base_url: str | None, api_key: str | None) -> None:
    """Refuse a server other than Anthropic's without its own key.

    Raises:
        ValueError: If only the address is there. The SDK would send it Anthropic's key.
    """
    if base_url and not api_key:
        raise ValueError("Set api_key_env next to base_url to the key for that server.")
