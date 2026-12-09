from __future__ import annotations

from typing import Protocol, runtime_checkable

from hachi.core.agent import ToolRegistry


@runtime_checkable
class IntegrationService(Protocol):
    """Contract for integration services that register tools."""

    def register_tools(self, registry: ToolRegistry) -> None: ...
