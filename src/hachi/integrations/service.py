"""The protocol every native integration service follows."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry


class IntegrationService(Protocol):
    """A service that gives the agent the tools of one integration area.

    Gmail, Notion pages, and Slack chat are each a service; the
    ``NATIVE_INTEGRATIONS`` table in :mod:`hachi.integrations.registry` lists the
    services each integration builds.
    """

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register this service's tools in the agent's tool registry.

        Args:
            registry: The agent's tool registry.
        """
        ...
