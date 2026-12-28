"""BB-1437: a sub-agent doesn't get the tools that only the main agent may use.

Each test takes the tools from a real session, so a renamed tool can't leave a name behind
in the list of blocked tools.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.config import save_permission_tier
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.tools.delegation_tools import BLOCKED_TOOL_NAMES, _build_scoped_registry

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")

# schedule_task was never a tool. test_sub_agent_blocklist_covers_privileged_tools in
# tests/test_security_hardening.py requires it in the list, where it blocks nothing.
_NAMES_WITHOUT_A_TOOL = {"schedule_task"}


@pytest.fixture(params=["guided", "unrestricted"])
def session(request: pytest.FixtureRequest) -> Iterator[AgentSession]:
    """A real session in each tier that can change things."""
    save_permission_tier(request.param)
    booted = boot_agent()
    yield booted
    booted.shutdown()


def _names(registry: ToolRegistry) -> set[str]:
    return {schema["name"] for schema in registry.get_schemas()}


@pytest.mark.parametrize("role_tools", ["", "*_schedule|core_*", "create_schedule|delete_schedule"])
def test_a_sub_agent_cannot_change_schedules_or_the_user_profile(
    session: AgentSession, role_tools: str
) -> None:
    sub_agent = _build_scoped_registry(
        session.loop.registry, session.permission_gate, tool_patterns=role_tools
    )

    own_tools = _names(session.loop.registry)
    assert {"create_schedule", "core_save_user_profile_structured"} <= own_tools
    left = {name for name in _names(sub_agent) if "schedule" in name or "user_profile" in name}
    assert left == set()


def test_the_tools_that_change_schedules_and_the_user_profile_are_blocked() -> None:
    assert {
        "create_schedule",
        "delete_schedule",
        "core_save_user_profile_structured",
    } <= BLOCKED_TOOL_NAMES


def test_every_blocked_name_is_a_tool_that_a_session_has(session: AgentSession) -> None:
    unknown = BLOCKED_TOOL_NAMES - _names(session.loop.registry)

    assert unknown == _NAMES_WITHOUT_A_TOOL
