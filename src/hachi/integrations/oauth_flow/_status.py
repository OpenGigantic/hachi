"""Report each connector's status: configured, connected, and where its credential is."""

from __future__ import annotations

from typing import Any

from hachi.core.config import read_env
from hachi.integrations.connector_registry import (
    OAUTH2_CLIENT_ID_ALIASES,
    ConnectorDef,
    get_connector,
)
from hachi.integrations.oauth_flow._apikey import (
    _apikey_credential_source,
    is_apikey_connector_configured,
)
from hachi.integrations.oauth_flow._stores import _token_store


def _oauth2_credential_source(connector: ConnectorDef) -> str | None:
    """Return where the OAuth2 client-id credential was found.

    Checks the same resolution order as :meth:`ConnectorDef.client_id`:
    canonical env var first, then any registered legacy alias.

    Args:
        connector: The :class:`ConnectorDef` to inspect.

    Returns:
        ``"env"`` when a client id is found in any env var, ``None`` otherwise.
        (OAuth2 credentials never live in the vault; they come only from env.)
    """
    if connector.client_id_env and read_env(connector.client_id_env):
        return "env"
    alias_pair = OAUTH2_CLIENT_ID_ALIASES.get(connector.id)
    if alias_pair and alias_pair[0] and read_env(alias_pair[0]):
        return "env"
    return None


def connector_status(connector_id: str) -> dict[str, Any]:
    """Return status fields for a single connector.

    No GitHub API calls. Checks env vars, stored token/vault presence, and the
    local gh CLI for GitHub.

    For ``apikey`` connectors the ``configured`` flag is ``True`` when all
    required credential fields are present (vault or env).  The ``connected``
    flag mirrors ``configured`` for apikey connectors (no separate token state).

    For ``oauth2`` connectors, ``configured`` means client creds are in env and
    ``connected`` means a real token is stored. For GitHub, an authenticated
    local gh CLI login marks the connector configured and connected.

    Also returns ``credential_fields`` from the registry so the UI can render
    the appropriate credential form without a separate registry lookup.

    The ``source`` field (contract C-CREDSOURCE) indicates where the satisfying
    credential was found:
    - ``"env"``: satisfied by an environment variable (canonical or alias).
    - ``"vault"``: satisfied by the credential vault (apikey connectors only).
    - ``"gh"``: satisfied by the local gh CLI login (GitHub only).
    - ``null``: connector is not configured / no credential found.

    For GitHub, the result also includes ``gh_cli`` with ``installed`` and
    ``authenticated`` flags for the local gh CLI.

    Args:
        connector_id: Connector slug.

    Returns:
        Dict with ``auth_type``, ``configured``, ``connected``, ``status``,
        ``source``, and ``credential_fields``. GitHub entries also include
        ``gh_cli``.
    """
    connector = get_connector(connector_id)
    if connector is None:
        return {
            "auth_type": "none",
            "configured": False,
            "connected": False,
            "status": "unknown",
            "source": None,
            "credential_fields": [],
        }

    # Bug 2: tri-state for connectors backed by an optional Python package.
    # Check package availability before credential presence so "unavailable"
    # (package missing) is distinct from "disconnected" (package present, no key).
    package_installed: bool | None = None
    if connector_id == "tavily":
        import importlib.util

        package_installed = importlib.util.find_spec("tavily") is not None

    gh_cli: dict[str, bool] | None = None
    if connector.auth_type == "oauth2":
        connected = _token_store.is_connected(connector_id)
        configured = connector.is_configured()
        status = "connected" if connected else ("configured" if configured else "disconnected")
        source: str | None = _oauth2_credential_source(connector) if configured else None
        if connector_id == "github":
            from hachi.integrations.github import gh_cli_installed, gh_cli_token

            gh_installed = gh_cli_installed()
            gh_authenticated = bool(gh_cli_token())
            gh_cli = {"installed": gh_installed, "authenticated": gh_authenticated}
            if gh_authenticated:
                connected = True
                configured = True
                source = "gh"
                status = "connected"
    elif connector.auth_type == "apikey":
        configured = is_apikey_connector_configured(connector_id)
        connected = configured  # apikey connectors are "connected" when all creds are present
        if package_installed is False:
            # Package not installed: override status so UI shows install guidance,
            # not a dead-end key-entry form.
            status = "unavailable"
            connected = False
        else:
            status = "connected" if configured else "disconnected"
        source = _apikey_credential_source(connector_id) if configured else None
    else:
        configured = False
        connected = False
        status = "disconnected"
        source = None

    result: dict[str, Any] = {
        "auth_type": connector.auth_type,
        "configured": configured,
        "connected": connected,
        "status": status,
        "source": source,
        "credential_fields": list(connector.credential_fields),
    }
    if package_installed is not None:
        result["package_installed"] = package_installed
    if gh_cli is not None:
        result["gh_cli"] = gh_cli
    return result


def all_connector_statuses() -> list[dict[str, Any]]:
    """Return status dicts for all registered connectors.

    No network calls.  Fast enough for the integrations list endpoint.
    Includes ``credential_fields`` for each connector so the UI can render
    the appropriate credential form without a separate round-trip.
    """
    from hachi.integrations.connector_registry import list_connectors

    result: list[dict[str, Any]] = []
    for conn in list_connectors():
        base = connector_status(conn.id)
        result.append(
            {
                "id": conn.id,
                "name": conn.name,
                "category": conn.category,
                **base,
            }
        )
    return result
