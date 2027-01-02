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
    from hachi.core.mcp._client import MCPManager, MCPServerConfig
    from hachi.core.mcp._configured_servers import ConfiguredServer, configured_servers
    from hachi.core.mcp._server import MCP_PROTOCOL_VERSION, HachiMCPServer, MCPServerBackend

_EXPORTS = {
    "MCP_PROTOCOL_VERSION": "_server",
    "ConfiguredServer": "_configured_servers",
    "HachiMCPServer": "_server",
    "MCPManager": "_client",
    "MCPServerBackend": "_server",
    "MCPServerConfig": "_client",
    "configured_servers": "_configured_servers",
}

__all__ = [
    "MCP_PROTOCOL_VERSION",
    "ConfiguredServer",
    "HachiMCPServer",
    "MCPManager",
    "MCPServerBackend",
    "MCPServerConfig",
    "configured_servers",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
