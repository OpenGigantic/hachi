"""BB-1352: a tool result with a lone surrogate reaches the model repaired.

A tool can return one from a file name that isn't valid UTF-8, a PDF, or an MCP server.
"""

from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any

import pytest

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry, ToolResultBlocks
from hachi.core.llm import LLMResponse, ToolCall

_SCHEMA = {
    "name": "list_names",
    "description": "Lists file names.",
    "input_schema": {"type": "object", "properties": {}},
}


class _Model:
    """Calls the tool once, then answers. It encodes each request, as a real client does."""

    model = "fake"

    def __init__(self) -> None:
        self.requests = 0

    def generate_stream(self, **request: Any) -> Generator[str, None, LLMResponse]:
        for message in request["messages"]:
            json.dumps(message.content, ensure_ascii=False).encode("utf-8")
        self.requests += 1
        if self.requests == 1:
            return LLMResponse(tool_calls=[ToolCall(id="t1", name="list_names", input={})])
        yield "done"
        return LLMResponse(content="done")


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ("caf\udce9.txt", "caf\ufffd.txt"),
        (["caf\udce9.txt"], "caf\\udce9.txt"),
        (
            ToolResultBlocks([{"type": "text", "text": "caf\udce9.txt"}], summary="caf\udce9.txt"),
            "caf\ufffd.txt",
        ),
    ],
    ids=["text", "list-shown-as-its-repr", "blocks"],
)
def test_a_tool_result_is_repaired_before_anyone_reads_it(result: object, expected: str) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    registry = ToolRegistry()
    registry.register(_SCHEMA, lambda: result)
    memory = SubAgentMemory()
    loop = ExecutionLoop(
        _Model(),  # type: ignore[arg-type]
        registry,
        memory,  # type: ignore[arg-type]
        base_system_prompt="You help.",
        on_event=lambda name, payload: events.append((name, payload)),
    )
    loop.add_user_message("which files are there?")

    assert loop.run() == "done"
    [shown] = [payload["result"] for name, payload in events if name == "tool_result"]
    assert expected in shown
    assert "\udce9" not in shown
