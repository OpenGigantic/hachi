"""OAuth 2.0 authorization-code flow for the Hachi gateway.

This module implements the server-side OAuth 2.0 authorization-code flow
that the frontend's integration settings screen drives via browser popups.

Flow summary
------------
1. Frontend calls ``POST /integrations/{id}/oauth/start``
   → server generates a random ``state`` token, builds the provider's
     authorize URL, stores {state → connector_id} with a 10-minute TTL,
     returns ``{"authorization_url": "..."}`` to the frontend.

2. Frontend opens the URL in a popup window.  The user grants consent.
   Provider redirects the popup to ``GET /integrations/oauth/callback?code=...&state=...``.

3. Callback handler:
   - Validates ``state`` (CSRF defense) and rejects unknown / expired states.
   - Validates ``connector_id`` against the registry.
   - Exchanges ``code`` for tokens at the provider's ``token_url`` via ``httpx``.
   - Stores tokens via the existing ``SecretStore`` (keyring / encrypted-file).
   - Returns a tiny HTML page that postMessages to the opener and closes itself.

4. Frontend calls ``POST /integrations/{id}/disconnect``
   → revokes the token at the provider (best-effort) and deletes stored tokens.

Security
--------
- ``state`` is generated with ``secrets.token_urlsafe(32)`` (256 bits of entropy).
- State is stored in a process-local dict with a 10-minute TTL.  Expired or
  unknown state → HTTP 400.  Each state is single-use (deleted on first use).
- Connector id is validated against the registry before any processing.
- Tokens are NEVER logged.  Only the connector id is reflected in HTML output.
- The callback HTML only emits a fixed postMessage payload. No query param
  values are interpolated into the HTML to prevent XSS.
- ``httpx`` is used for all HTTP calls (no ``requests``, no ``subprocess``).

Token storage
-------------
Tokens are serialized to JSON and stored under the key
    ``oauth2.<connector_id>``
using the existing ``SecretStore`` (``create_default_secret_store()``),
which tries the OS keyring (Windows Credential Manager / macOS Keychain /
Linux Secret Service) and falls back to Fernet-encrypted file storage.

Configuration
-------------
- ``HACHI_OAUTH_REDIRECT_BASE``: base URL the gateway is reachable at for the
  OAuth redirect.  Default: ``http://localhost:8787``.  The provider's OAuth app
  must have ``<base>/integrations/oauth/callback`` registered as an allowed
  redirect URI.
"""

from hachi.integrations.oauth_flow._apikey import (
    clear_apikey_credentials,
    get_apikey_credential,
    is_apikey_connector_configured,
    store_apikey_credential,
)
from hachi.integrations.oauth_flow._flow import (
    delete_saved_tokens,
    oauth_callback,
    oauth_disconnect,
    oauth_start,
    refresh_oauth_token,
    revoke_saved_tokens,
)
from hachi.integrations.oauth_flow._pages import (
    _callback_html_error,
    _callback_html_ok,
)
from hachi.integrations.oauth_flow._status import (
    all_connector_statuses,
    connector_status,
)
from hachi.integrations.oauth_flow._stores import (
    OAuthStateStore,
    OAuthTokenStore,
    redirect_uri,
)

__all__ = [
    "OAuthStateStore",
    "OAuthTokenStore",
    "_callback_html_error",
    "_callback_html_ok",
    "all_connector_statuses",
    "clear_apikey_credentials",
    "connector_status",
    "delete_saved_tokens",
    "get_apikey_credential",
    "is_apikey_connector_configured",
    "oauth_callback",
    "oauth_disconnect",
    "oauth_start",
    "redirect_uri",
    "refresh_oauth_token",
    "revoke_saved_tokens",
    "store_apikey_credential",
]
