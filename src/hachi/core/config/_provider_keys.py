"""Which address a provider's key belongs to.

Chat, setup, ``hachi doctor``, and the web chat's connection test ask here, so a key goes only
to the vendor that issued it or to the address that the settings name it for (BB-334, BB-1434).
"""

from __future__ import annotations

from hachi.core.config._loader import read_env

ANTHROPIC_ADDRESS = "https://api.anthropic.com"


def other_anthropic_address(base_url: str | None) -> str | None:
    """Return the server that *base_url* names, or None when it is Anthropic's own.

    The result leaves out a final ``/v1``, which the Anthropic SDK adds itself.
    """
    server = _server(base_url)
    return None if server in ("", ANTHROPIC_ADDRESS) else server


def takes_anthropic_key(address: str | None) -> bool:
    """Return whether the key in ``ANTHROPIC_API_KEY`` belongs to *address*.

    Args:
        address: What ``other_anthropic_address`` returned. The key also belongs to the
            server in ``ANTHROPIC_BASE_URL``, because the two variables go together.
    """
    return address is None or address == _server(read_env("ANTHROPIC_BASE_URL"))


def locate_server(kind: str, base_url: str | None, own_address: str) -> tuple[str, bool]:
    """Return the address that chats use, and whether the vendor's own key belongs to it.

    An address in the environment counts when the settings name none, as it does for chats.
    """
    if kind == "anthropic":
        # The Anthropic SDK reads the variable whenever it isn't given another server.
        other = other_anthropic_address(base_url) or other_anthropic_address(
            read_env("ANTHROPIC_BASE_URL")
        )
        return other or own_address, takes_anthropic_key(other)
    from_env = read_env("OPENAI_BASE_URL") if kind == "openai-compatible" else None
    address = (base_url or from_env or own_address).rstrip("/")
    return address, address == own_address.rstrip("/")


def _server(base_url: str | None) -> str:
    return (base_url or "").strip().rstrip("/").removesuffix("/v1")


def sendable_key_variable(
    vendor_variable: str,
    api_key_env: str | None,
    api_key_ref: str | None = None,
    *,
    is_own_address: bool,
) -> str:
    """Return the variable whose key a provider's server may receive.

    Args:
        vendor_variable: The variable for the vendor's own key, such as ``ANTHROPIC_API_KEY``.
        api_key_env: The variable that the settings name.
        api_key_ref: The stored key that the settings name.
        is_own_address: Whether the server is the vendor's own.

    Returns:
        The variable, or an empty string when none may be used.
    """
    if is_own_address:
        return api_key_env or ("" if api_key_ref else vendor_variable)
    # The web chat records the vendor's variable next to a key it stored, for the case that
    # the stored key is gone. That isn't the user naming it for this server.
    is_recorded = api_key_env == vendor_variable and api_key_ref not in (None, "", api_key_env)
    return "" if is_recorded else api_key_env or ""
