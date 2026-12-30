"""Check, store, and test the API-key credentials of an integration connector.

The ``/integrations/{connector_id}/credentials`` routes call these, so the handlers
only parse the request and shape the response.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any, cast

from fastapi.responses import JSONResponse

from hachi.core.config import read_env
from hachi.gateway.errors import error_response

if TYPE_CHECKING:
    from hachi.integrations.connector_registry import ConnectorDef

_log = logging.getLogger(__name__)


def lookup_connector(connector_id: str) -> ConnectorDef | JSONResponse:
    """Return the connector, or a 400 for a malformed id or a 404 for an unknown one."""
    from hachi.integrations.connector_registry import get_connector

    if not re.match(r"^[a-z0-9_-]+$", connector_id):
        return error_response(400, "invalid_connector_id", "Connector id is not valid")
    connector = get_connector(connector_id)
    if connector is None:
        return error_response(404, "unknown_connector", f"Unknown connector: {connector_id!r}")
    return connector


def checked_apikey_fields(
    connector: ConnectorDef, connector_id: str, fields_payload: object
) -> dict[str, str] | JSONResponse:
    """Return the fields to store, or a 422 when the connector or the fields don't fit.

    The connector must be an API-key one, only keys declared in its
    ``credential_fields`` are accepted, and each value must be a non-empty string.
    """
    if connector.auth_type != "apikey":
        return error_response(
            422,
            "wrong_auth_type",
            f"Connector {connector_id!r} uses {connector.auth_type!r} auth, not apikey",
        )
    if not isinstance(fields_payload, dict):
        return error_response(422, "invalid_payload", 'Body must be {"fields": {...}}')

    allowed_keys = {f["key"] for f in connector.credential_fields}
    for key, value in fields_payload.items():
        if key not in allowed_keys:
            return error_response(
                422,
                "unknown_field",
                f"Field key {key!r} is not declared for connector {connector_id!r}. "
                f"Allowed keys: {sorted(allowed_keys)}",
            )
        if not isinstance(value, str) or not value.strip():
            return error_response(
                422,
                "empty_value",
                f"Value for field {key!r} must be a non-empty string",
            )
    # Every key is declared and every value is a non-empty string, checked above.
    return cast("dict[str, str]", fields_payload)


def store_apikey_fields(connector_id: str, fields: dict[str, str]) -> None:
    """Store each field in the vault, and make Tavily the search provider when it's set up."""
    from hachi.integrations.oauth_flow import store_apikey_credential

    for key, value in fields.items():
        store_apikey_credential(connector_id, key, value.strip())
    # Tavily-first: when the Tavily connector is configured via the UI,
    # also persist [search] provider = "tavily" to settings.toml so the search
    # provider activates at next boot without manual config edits.
    # Contract C-SEARCHFALLBACK: the search.provider field drives auto-registration
    # in registry.py; we only persist the TOML value here.
    if connector_id == "tavily":
        _persist_tavily_search_provider()


def _persist_tavily_search_provider() -> None:
    try:
        from hachi.core.config import edit_saved_settings

        with edit_saved_settings() as config:
            config.search.provider = "tavily"
        _log.info("post_credentials: persisted [search] provider='tavily' to settings.toml")
    except Exception:
        # Non-fatal: credential is stored, TOML update is best-effort.
        _log.warning(
            "post_credentials: failed to persist [search] provider for tavily",
            exc_info=True,
        )


def search_fallback_active() -> bool:
    """Return True when no search provider is registered, so browsing is the fallback.

    Contract C-SEARCHFALLBACK: the frontend shows a "web search unavailable" badge on
    the Tavily integration card when this is True.
    """
    try:
        from hachi.gateway.shared_services import ProcessSharedServices

        _shared = ProcessSharedServices.instance()
        _pr = getattr(_shared, "provider_registry", None) if _shared is not None else None
        if _pr is not None and hasattr(_pr, "get_search"):
            return bool(_pr.get_search() is None)
        # No booted session has published a registry yet. Evaluate the saved
        # config and credentials so a key stored in Integrations clears the
        # fallback notice before the first chat starts (BB-233).
        from hachi.core.config import load_effective_config
        from hachi.core.providers.registry import ProviderRegistry

        registry = ProviderRegistry.from_config(load_effective_config())
        return bool(registry.get_search() is None)
    except Exception:
        return True


def probe_connector_credentials(connector_id: str) -> dict[str, Any]:
    """Validate a connector's stored credentials with a bounded live probe.

    Returns ``{"ok": bool, "message": str}``. It never echoes the secret and never
    raises: a failed or timed-out probe yields ``ok: false`` with a short message.
    Connectors without a cheap probe report ``ok: true`` with a "stored; live test not
    available" message, so the UI still confirms the credential was saved.
    """
    try:
        if connector_id == "tavily":
            return _probe_tavily()
        if connector_id == "telegram":
            return _probe_telegram()
        return _probe_stored_credential(connector_id)
    except Exception as exc:  # never leak secrets or stack traces to the client
        return {"ok": False, "message": f"Test failed: {type(exc).__name__}"}


def _resolve_secret(connector_id: str, field: str) -> str | None:
    """Return a credential field from the vault or else the environment, and never log it.

    The web UI and the CLI save it under two names (BB-14, BB-1479).
    """
    from hachi.core.security import CredentialVault

    for name in (f"apikey.{connector_id}.{field}", field):
        try:
            value = CredentialVault().get_token(name)
        except ValueError:  # Nothing is stored under this name.
            continue
        except Exception:  # noqa: BLE001 - an unreadable vault reads as absent
            _log.debug("Could not read a credential of %s", connector_id, exc_info=True)
            break
        if value:
            return str(value)
    return read_env(field) or read_env(field.upper()) or None


def _probe_tavily() -> dict[str, Any]:
    key = _resolve_secret("tavily", "tavily_api_key")
    if not key:
        return {"ok": False, "message": "No Tavily API key stored."}
    import httpx

    resp = httpx.post(
        "https://api.tavily.com/search",
        json={"api_key": key, "query": "ping", "max_results": 1},
        timeout=8.0,
    )
    if resp.status_code == 200:
        return {
            "ok": True,
            "message": "Tavily reachable. API key is valid.",
        }
    if resp.status_code in (401, 403):
        return {"ok": False, "message": "Tavily rejected the API key."}
    return {
        "ok": False,
        "message": f"Tavily returned HTTP {resp.status_code}.",
    }


def _probe_telegram() -> dict[str, Any]:
    token = _resolve_secret("telegram", "telegram_bot_token")
    if not token:
        return {"ok": False, "message": "No Telegram bot token stored."}
    import httpx

    resp = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=8.0)
    if resp.status_code == 200 and resp.json().get("ok"):
        name = resp.json().get("result", {}).get("username", "bot")
        return {
            "ok": True,
            "message": f"Telegram bot @{name} reachable.",
        }
    return {"ok": False, "message": "Telegram rejected the bot token."}


def _probe_stored_credential(connector_id: str) -> dict[str, Any]:
    # Generic: confirm a credential is present; no live probe available.
    from hachi.integrations.oauth_flow import connector_status

    st = connector_status(connector_id)
    if st.get("status") in {"connected", "configured"}:
        return {
            "ok": True,
            "message": "Credential stored; live test not available for this connector.",
        }
    return {
        "ok": False,
        "message": "No credential configured for this connector.",
    }
