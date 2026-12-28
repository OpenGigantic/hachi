"""The address and key for a connection test of an Anthropic provider."""

from __future__ import annotations

from hachi.core.config import (
    ANTHROPIC_ADDRESS,
    default_api_key_env_for,
    other_anthropic_address,
    read_env,
    takes_anthropic_key,
)
from hachi.core.security import ValidationResult
from hachi.gateway._net_guard import validate_gateway_outbound_url


def locate_models(base_url: str) -> tuple[str, ValidationResult]:
    """Return where the server in *base_url* lists its models, and the address to connect to.

    Raises:
        ValueError: If the server is on a private network.
    """
    url = (other_anthropic_address(base_url) or ANTHROPIC_ADDRESS) + "/v1/models"
    checked = validate_gateway_outbound_url(url, allow_loopback=False)
    if not checked.ok:
        raise ValueError("blocked: base_url resolves to a private or loopback address")
    return url, checked


def read_vendor_key(base_url: str) -> str | None:
    """Return the key in ``ANTHROPIC_API_KEY`` when it belongs to the server in *base_url*."""
    if not takes_anthropic_key(other_anthropic_address(base_url)):
        return None
    return read_env(default_api_key_env_for("anthropic")) or None
