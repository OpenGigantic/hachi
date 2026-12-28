"""The in-process gateway runtime: gateway API calls served by an AgentSession in this process.

``_InProcessGatewayRuntime`` combines one mixin per area of the gateway API with the
core in ``_base``.
"""

from __future__ import annotations

from hachi.cli.gateway_runtime._authoring import _AuthoringMixin
from hachi.cli.gateway_runtime._base import (
    _RuntimeBase,
    active_runtime,
    resident_worker,
    set_active_runtime,
)
from hachi.cli.gateway_runtime._config import _ConfigMixin
from hachi.cli.gateway_runtime._deleted_session import forget_late_writes
from hachi.cli.gateway_runtime._mcp import _MCPMixin
from hachi.cli.gateway_runtime._ownership import _OwnershipMixin
from hachi.cli.gateway_runtime._permissions import _PermissionsMixin
from hachi.cli.gateway_runtime._providers import _ProvidersMixin
from hachi.cli.gateway_runtime._reports import _ReportsMixin
from hachi.cli.gateway_runtime._requests import _RequestsMixin
from hachi.cli.gateway_runtime._resume import _ResumeMixin, continue_task, may_continue_task
from hachi.cli.gateway_runtime._schedules import _SchedulesMixin
from hachi.cli.gateway_runtime._skills import _SkillsMixin


class _InProcessGatewayRuntime(
    _ConfigMixin,
    _SkillsMixin,
    _AuthoringMixin,
    _ProvidersMixin,
    _PermissionsMixin,
    _MCPMixin,
    _RequestsMixin,
    _OwnershipMixin,
    _ResumeMixin,
    _SchedulesMixin,
    _ReportsMixin,
    _RuntimeBase,
):
    """Bridge gateway API calls to the in-process AgentSession runtime."""


__all__ = [
    "_InProcessGatewayRuntime",
    "active_runtime",
    "continue_task",
    "forget_late_writes",
    "may_continue_task",
    "resident_worker",
    "set_active_runtime",
]
