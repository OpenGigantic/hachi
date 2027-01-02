"""The MCP client: connecting to MCP servers and calling their tools.

Code outside this package imports only the names below. ``_client`` holds the
server configuration, the stdio and HTTP transports, and the manager that starts
servers. ``_offered_tools`` registers their tools and follows their changes,
``_tool_call`` says what a request can come to besides its answer, and
``_configured_servers`` lists what is configured without starting it.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.mcp._capabilities import (
        MCPCapabilityError,
        MCPPrompt,
        MCPPromptArgument,
        MCPPromptMessage,
        MCPPromptResult,
        MCPResource,
        MCPResourceContent,
        get_prompt,
        list_prompts,
        list_resources,
        read_resource,
    )
    from hachi.core.mcp._client import MCPManager, MCPServerConfig
    from hachi.core.mcp._configured_servers import ConfiguredServer, configured_servers
    from hachi.core.mcp._oauth import (
        AuthorizationServerMetadata,
        MCPOAuthError,
        MCPOAuthToken,
        MCPOAuthTokenStore,
        OAuthAuthorizationRequest,
        OAuthCodeExchangeRequest,
        PKCEChallenge,
        ProtectedResourceMetadata,
        build_authorization_url,
        discover_oauth_metadata,
        exchange_authorization_code,
        generate_pkce_challenge,
        refresh_access_token,
        register_dynamic_client,
        resolve_oauth_headers,
    )

_EXPORTS = {
    "AuthorizationServerMetadata": "_oauth",
    "ConfiguredServer": "_configured_servers",
    "MCPCapabilityError": "_capabilities",
    "MCPManager": "_client",
    "MCPOAuthError": "_oauth",
    "MCPOAuthToken": "_oauth",
    "MCPOAuthTokenStore": "_oauth",
    "MCPPrompt": "_capabilities",
    "MCPPromptArgument": "_capabilities",
    "MCPPromptMessage": "_capabilities",
    "MCPPromptResult": "_capabilities",
    "MCPResource": "_capabilities",
    "MCPResourceContent": "_capabilities",
    "MCPServerConfig": "_client",
    "OAuthAuthorizationRequest": "_oauth",
    "OAuthCodeExchangeRequest": "_oauth",
    "PKCEChallenge": "_oauth",
    "ProtectedResourceMetadata": "_oauth",
    "build_authorization_url": "_oauth",
    "configured_servers": "_configured_servers",
    "discover_oauth_metadata": "_oauth",
    "exchange_authorization_code": "_oauth",
    "generate_pkce_challenge": "_oauth",
    "get_prompt": "_capabilities",
    "list_prompts": "_capabilities",
    "list_resources": "_capabilities",
    "read_resource": "_capabilities",
    "refresh_access_token": "_oauth",
    "register_dynamic_client": "_oauth",
    "resolve_oauth_headers": "_oauth",
}

__all__ = [
    "AuthorizationServerMetadata",
    "ConfiguredServer",
    "MCPCapabilityError",
    "MCPManager",
    "MCPOAuthError",
    "MCPOAuthToken",
    "MCPOAuthTokenStore",
    "MCPPrompt",
    "MCPPromptArgument",
    "MCPPromptMessage",
    "MCPPromptResult",
    "MCPResource",
    "MCPResourceContent",
    "MCPServerConfig",
    "OAuthAuthorizationRequest",
    "OAuthCodeExchangeRequest",
    "PKCEChallenge",
    "ProtectedResourceMetadata",
    "build_authorization_url",
    "configured_servers",
    "discover_oauth_metadata",
    "exchange_authorization_code",
    "generate_pkce_challenge",
    "get_prompt",
    "list_prompts",
    "list_resources",
    "read_resource",
    "refresh_access_token",
    "register_dynamic_client",
    "resolve_oauth_headers",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
