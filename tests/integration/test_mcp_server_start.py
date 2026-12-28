"""A local MCP server is ready as soon as it answers, not after a fixed wait (BB-417).

Each request of the OpenAI-compatible API starts the configured servers for its agent, so
a wait at every start is a wait at every request.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator

import pytest

from hachi.core.mcp import MCPManager, MCPServerConfig

_SERVER = """
import json, sys, time
time.sleep(float(sys.argv[1]))
for line in sys.stdin:
    request = json.loads(line)
    if "id" in request:
        result = {"tools": [{"name": "read_item", "description": "Reads an item."}]}
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
"""


@pytest.fixture
def manager() -> Iterator[MCPManager]:
    manager = MCPManager()
    yield manager
    manager.shutdown()


def _start(manager: MCPManager, code: str, *args: str) -> tuple[bool, float]:
    """Start a server that has a second for each answer.

    Returns:
        Whether it started, and how many seconds that took.
    """
    config = MCPServerConfig(
        name="local",
        command=sys.executable,
        args=["-c", code, *args],
        request_timeout_seconds=1,
    )
    started_at = time.monotonic()
    return manager.setup_from_config(config), time.monotonic() - started_at


def test_a_server_that_is_ready_at_once_starts_at_once(manager: MCPManager) -> None:
    is_started, seconds = _start(manager, _SERVER, "0")

    assert is_started
    assert manager.get_server_tool_count("local") == 1
    assert seconds < 5


def test_a_server_that_is_downloaded_first_still_starts(manager: MCPManager) -> None:
    is_started, _seconds = _start(manager, _SERVER, "2.5")

    assert is_started
    assert manager.get_server_tool_count("local") == 1


def test_a_server_that_exits_does_not_start(manager: MCPManager) -> None:
    is_started, seconds = _start(manager, "raise SystemExit(1)")

    assert not is_started
    assert seconds < 5
