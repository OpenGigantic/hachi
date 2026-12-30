"""Credentials for API-key connectors: store, read, clear, and check them."""

from __future__ import annotations

import logging

from hachi.core.config import read_env
from hachi.core.security import CredentialVault, delete_each
from hachi.integrations.connector_registry import (
    get_connector,
)

_log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# API-key credential storage (for apikey connectors)
# ---------------------------------------------------------------------------

_APIKEY_PREFIX = "apikey."


def _apikey_vault_key(connector_id: str, field_key: str) -> str:
    """Compute the vault storage key for a single apikey credential field.

    Convention: ``apikey.<connector_id>.<field_key>``
    This namespace is separate from OAuth2 tokens (``oauth2.*``) so the two
    never collide, even if a connector changes auth_type in the future.

    Args:
        connector_id: Connector slug (e.g. ``"telegram"``).
        field_key: Credential field key (e.g. ``"telegram_bot_token"``).

    Returns:
        Vault storage key string.
    """
    return f"{_APIKEY_PREFIX}{connector_id}.{field_key}"


def store_apikey_credential(connector_id: str, field_key: str, value: str) -> None:
    """Persist a single apikey credential field for a connector.

    Args:
        connector_id: Connector slug.
        field_key: The ``key`` from the connector's :attr:`credential_fields`.
        value: The credential value to store.  Must be non-empty.

    Raises:
        ValueError: If ``value`` is empty or ``field_key`` is blank.
    """
    if not field_key:
        raise ValueError("field_key must be non-empty")
    if not value:
        raise ValueError(f"Credential value for {field_key!r} must be non-empty")

    vault = CredentialVault()
    vault.set_token(_apikey_vault_key(connector_id, field_key), value)
    _log.debug("Stored apikey credential connector=%s field=%s", connector_id, field_key)


def get_apikey_credential(connector_id: str, field_key: str) -> str | None:
    """Retrieve a stored apikey credential field value.

    Args:
        connector_id: Connector slug.
        field_key: Credential field key.

    Returns:
        The stored value, or ``None`` if absent.
    """
    vault = CredentialVault()
    try:
        val = vault.get_token(_apikey_vault_key(connector_id, field_key))
        return str(val) if val is not None else None
    except ValueError:
        # get_token raises ValueError for a credential that isn't stored.
        return None
    except Exception:  # noqa: BLE001 - an unreadable vault reads as absent
        _log.debug(
            "Could not read credential %s for connector=%s", field_key, connector_id, exc_info=True
        )
        return None


def find_apikey_credential(
    vault: CredentialVault, connector_id: str, field_key: str
) -> tuple[str, str] | None:
    """Find a credential field under the name of the web UI, or else that of the CLI.

    Args:
        vault: The vault to look in.
        connector_id: Connector slug.
        field_key: Credential field key, which is also the name that ``hachi set`` uses.

    Returns:
        The name it is stored under and its value, or ``None`` if neither name has one.

    Raises:
        KeyStoreError: The key store can't be read.
    """
    for name in (_apikey_vault_key(connector_id, field_key), field_key):
        try:
            value = vault.get_token(name)
        except ValueError:  # Nothing is stored under this name.
            continue
        if value:
            return name, str(value)
    return None


def clear_apikey_credentials(connector_id: str) -> None:
    """Remove all stored apikey credentials for a connector.

    Iterates over the connector's declared ``credential_fields`` and deletes
    each from the vault.  Missing keys are silently skipped.

    Args:
        connector_id: Connector slug.

    Raises:
        KeyStoreError: A field wasn't deleted, or a copy is left. The others are gone.
    """
    connector = get_connector(connector_id)
    if connector is None:
        return

    names = [_apikey_vault_key(connector_id, f["key"]) for f in connector.credential_fields]
    delete_each(names, CredentialVault().delete_token)
    _log.info("Cleared apikey credentials for connector=%s", connector_id)


def _env_value_for_field(field_key: str) -> str | None:
    """Check the conventional env var for a credential field.

    The convention (field_key uppercased) matches what :mod:`hachi.channels.whatsapp`
    and :mod:`hachi.channels.telegram_setup` read from ``os.environ``.

    Args:
        field_key: Credential field key.

    Returns:
        The env var value, or ``None`` if not set.
    """
    env_var = field_key.upper()
    return read_env(env_var) or None


def _apikey_credential_source(connector_id: str) -> str | None:
    """Return where the first required apikey credential was found.

    Checks vault then env for each required field, in the same order as
    :func:`is_apikey_connector_configured`.

    Args:
        connector_id: Connector slug.

    Returns:
        ``"vault"`` when the first satisfied required field came from the vault,
        ``"env"`` when it came from an environment variable, ``None`` when no
        required field is satisfied (i.e. the connector is not configured).
    """
    connector = get_connector(connector_id)
    if connector is None or connector.auth_type != "apikey":
        return None
    required_keys = connector.required_credential_keys()
    if not required_keys:
        return None
    for field_key in required_keys:
        vault_val = get_apikey_credential(connector_id, field_key)
        if vault_val:
            return "vault"
        env_val = _env_value_for_field(field_key)
        if env_val:
            return "env"
    return None


def is_apikey_connector_configured(connector_id: str) -> bool:
    """Return True iff all required (non-optional) credential fields are present.

    A field is considered present when:
    - Its value exists in the credential vault, OR
    - The conventional environment variable (field_key uppercased) is set.

    Args:
        connector_id: Connector slug.

    Returns:
        ``True`` when every required field has a value; ``False`` otherwise.
        Returns ``False`` for unknown connectors or connectors with no fields.
    """
    connector = get_connector(connector_id)
    if connector is None or connector.auth_type != "apikey":
        return False

    required_keys = connector.required_credential_keys()
    if not required_keys:
        # No required fields: consider it "configured" (e.g. legacy connectors).
        return True

    for field_key in required_keys:
        vault_val = get_apikey_credential(connector_id, field_key)
        env_val = _env_value_for_field(field_key)
        if not (vault_val or env_val):
            return False
    return True
