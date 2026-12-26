"""An agent loop that a test leaves open is closed after it."""

from __future__ import annotations

import threading

from hachi.core.agent import TOOL_THREAD_PREFIX, ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.eval.replay import ScriptedLLMClient
from hachi.core.llm import LLMResponse, ToolCall
from tests.agent_loops import closed_loops


def _tool_threads() -> set[threading.Thread]:
    return {t for t in threading.enumerate() if t.name.startswith(TOOL_THREAD_PREFIX)}


def test_the_tool_threads_of_an_open_loop_end() -> None:
    registry = ToolRegistry()
    registry.register({"name": "look", "description": "Look.", "input_schema": {}}, lambda: "seen")
    call = LLMResponse(tool_calls=[ToolCall(id="call-1", name="look", input={})])
    script = [call, LLMResponse(content="Done.")]
    before = _tool_threads()

    with closed_loops():
        loop = ExecutionLoop(ScriptedLLMClient(script), registry, SubAgentMemory())
        loop.add_user_message("Look at it.")
        assert loop.run() == "Done."
        started = _tool_threads() - before
        assert started

    for thread in started:
        thread.join(10)
        assert not thread.is_alive()
