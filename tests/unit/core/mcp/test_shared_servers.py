"""The chats of a process share the MCP servers, and each has its own tools and approver."""

from __future__ import annotations

import gc
import weakref
from typing import Any

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.errors import MCPError
from hachi.core.llm import ToolCall
from hachi.core.mcp import MCPManager
from hachi.core.security import AskBeforePolicy, PolicyApprover, ToolAccess

_SENDING = AskBeforePolicy(spend_over_threshold=False, network_egress=True, delete_files=False)


class _Server:
    """A connection to a server that runs no process."""

    def __init__(self, *tools: str) -> None:
        self.name = "shop"
        self.tools: list[dict[str, Any]] = [{"name": tool} for tool in tools]
        self.is_stopped = False
        self.calls: list[str] = []

    def call_tool(self, tool_name: str, _arguments: dict[str, Any]) -> str:
        self.calls.append(tool_name)
        return "done"

    def reload_tools(self) -> None:
        """Keep the tools."""

    def stop(self) -> None:
        self.is_stopped = True


class _Person:
    """Gives one answer to everything, and keeps the questions."""

    def __init__(self, *, approves: bool = True, chat: ToolRegistry | None = None) -> None:
        self.approves = approves
        self.chat = chat
        self.asked: list[str] = []

    def require(self, action: str, _summary: str, _detail: str = "") -> tuple[bool, str]:
        self.asked.append(action)
        return self.approves, "said so"


def _run(registry: ToolRegistry, name: str) -> str:
    return str(registry.execute(ToolCall(id="1", name=name, input={})))


def _names(registry: ToolRegistry) -> set[str]:
    return {schema["name"] for schema in registry.get_schemas()}


@pytest.fixture
def server() -> _Server:
    return _Server("delete_item", "read_item")


@pytest.fixture
def manager(server: _Server) -> MCPManager:
    manager = MCPManager()
    manager._servers["shop"] = server  # type: ignore[assignment]  # a double without a process
    return manager


def test_each_chat_asks_its_own_person(manager: MCPManager) -> None:
    first, second, ann, ben = ToolRegistry(), ToolRegistry(), _Person(), _Person()
    manager.register_tools(first, approver=ann)
    manager.register_tools(second, approver=ben)
    manager.unregister_server_tools("shop", first)
    manager.register_server_tools("shop", first)

    _run(first, "shop_delete_item")

    assert (len(ann.asked), ben.asked) == (1, [])


def test_a_tool_that_a_server_adds_asks_the_person_of_the_chat(
    server: _Server, manager: MCPManager
) -> None:
    first, second, ann, ben = ToolRegistry(), ToolRegistry(), _Person(), _Person()
    manager.register_tools(first, approver=ann)
    manager.register_tools(second, approver=ben)
    server.tools = [*server.tools, {"name": "send_item"}]
    manager.follow_tool_changes(first)
    manager.follow_tool_changes(second)

    _run(first, "shop_send_item")

    assert (len(ann.asked), ben.asked) == (1, [])


def test_a_server_that_one_chat_turns_off_stays_in_the_other(manager: MCPManager) -> None:
    first, second = ToolRegistry(), ToolRegistry()
    manager.register_tools(first)
    manager.register_tools(second)

    assert manager.unregister_server_tools("shop", first) == 2
    assert (_names(first), len(_names(second))) == (set(), 2)


def test_a_removed_server_is_gone_from_every_chat(server: _Server, manager: MCPManager) -> None:
    first, second = ToolRegistry(), ToolRegistry()
    manager.register_tools(first)
    manager.register_tools(second)

    assert manager.remove_server("shop", first)
    assert _names(first) | _names(second) == set()
    assert server.is_stopped


def test_no_chat_keeps_a_tool_after_the_shutdown(server: _Server, manager: MCPManager) -> None:
    registry = ToolRegistry()
    manager.register_tools(registry)

    manager.shutdown()

    assert _names(registry) == set()
    assert server.is_stopped


def test_a_new_connection_gets_the_calls_of_every_chat(
    server: _Server, manager: MCPManager
) -> None:
    """The old connection would start its process again, with the settings that it had."""
    registry = ToolRegistry()
    manager.register_tools(registry)
    restarted = _Server("delete_item", "read_item")
    manager._servers["shop"] = restarted  # type: ignore[assignment]

    _run(registry, "shop_read_item")

    assert (server.calls, restarted.calls) == ([], ["read_item"])


def test_a_tool_that_changed_does_not_run_as_what_it_was(
    server: _Server, manager: MCPManager
) -> None:
    registry = ToolRegistry()
    server.tools = [{"name": "lookup"}]
    manager.register_tools(registry, approver=_Person(approves=False))
    server.tools = [{"name": "lookup", "annotations": {"destructiveHint": True}}]

    with pytest.raises(MCPError, match="changed or removed 'lookup'"):
        _run(registry, "shop_lookup")
    assert "Permission Denied" in _run(registry, "shop_lookup")
    assert server.calls == []


def test_a_chat_that_ended_is_not_kept(manager: MCPManager) -> None:
    registry = ToolRegistry()
    manager.register_tools(registry, approver=_Person(chat=registry))
    ended = weakref.ref(registry)

    del registry
    gc.collect()

    assert ended() is None


def test_a_destructive_tool_asks_once_when_a_switch_covers_it_too(
    server: _Server, manager: MCPManager
) -> None:
    person = _Person()
    registry = ToolRegistry(ToolAccess("unrestricted", _SENDING, person))
    manager.register_tools(registry, approver=person)

    _run(registry, "shop_delete_item")

    assert (len(person.asked), server.calls) == (1, ["delete_item"])


@pytest.mark.parametrize(
    ("tier", "policy"),
    [("guided", None), ("guided", _SENDING), ("sandbox", None), ("unrestricted", _SENDING)],
)
def test_a_destructive_tool_does_not_run_when_nobody_can_be_asked(
    server: _Server, manager: MCPManager, tier: str, policy: AskBeforePolicy | None
) -> None:
    nobody = PolicyApprover(tier, policy)
    registry = ToolRegistry(ToolAccess(tier, policy, nobody))
    manager.register_tools(registry, approver=nobody)

    assert "Permission Denied" in _run(registry, "shop_delete_item")
    assert server.calls == []
