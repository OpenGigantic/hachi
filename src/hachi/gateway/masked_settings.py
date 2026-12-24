"""Hide the passwords in the settings that the gateway answers with."""

from __future__ import annotations

from typing import Any

from hachi.gateway.provider_routing import HIDDEN_VALUE


def hide_secrets(settings: Any) -> Any:
    """Return a dump of the settings with its secret values replaced by ``HIDDEN_VALUE``.

    The names of headers and variables stay, so that a person sees which ones are set.

    Args:
        settings: The dump, which this function changes in place.
    """
    if not isinstance(settings, dict):
        return settings
    servers = [settings.get("provider"), *_tables(settings, "providers")]
    for server in [*servers, *_tables(settings, "mcp_servers")]:
        for name in ("headers", "env"):
            if isinstance(server, dict) and isinstance(server.get(name), dict):
                server[name] = dict.fromkeys(server[name], HIDDEN_VALUE)
    for capability in _tables(settings, "capabilities"):
        if isinstance(capability, dict) and capability.get("secret_ref"):
            capability["secret_ref"] = HIDDEN_VALUE
    return settings


def _tables(settings: dict[str, Any], section: str) -> list[Any]:
    """Return the tables below ``[section]``, such as one for each named provider."""
    tables = settings.get(section)
    return list(tables.values()) if isinstance(tables, dict) else []
