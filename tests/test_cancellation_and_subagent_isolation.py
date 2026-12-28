"""Regression tests for parallel sub-agent isolation, schema forwarding, and stopped status."""

from __future__ import annotations

import json
import threading
from typing import TYPE_CHECKING, Any

from hachi.core.agent import LeaseManager, SubAgentReport, SubAgentStatus, ToolRegistry
from hachi.core.llm import LLMResponse, ToolCall, stoppable_by
from hachi.core.memory import InMemoryProvider
from hachi.og_engine.engine import SkillEngine
from hachi.tools.delegation_tools import _make_delegate_task, register_delegation_tools
from hachi.tools.og_tools import register_og_tools

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    import pytest

_EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


def test_delegate_parallel_tasks_propagates_skill_engine_and_lease_manager(
    tmp_path: Path,
) -> None:
    """Parallel sub-agents see shared skills, hide orchestrator scopes, and obey write leases."""
    og_file = tmp_path / "secret_ops.og"
    og_file.write_text(
        "::meta\n"
        "  title: Secret Ops\n"
        "\n"
        "::node[orch_only]\n"
        "->[:role=procedure]\n"
        "->[:scope=orchestrator]\n"
        "->[:keywords=secret-orch-token]\n"
        "::dense\n"
        "Orchestrator only secret\n"
        "::full\n"
        "TOP_SECRET_ORCH_ONLY\n"
        "::end\n"
        "\n"
        "::node[shared_info]\n"
        "->[:role=procedure]\n"
        "->[:scope=all]\n"
        "->[:keywords=shared-info-token]\n"
        "::dense\n"
        "Shared info\n"
        "::full\n"
        "PUBLIC_SHARED_INFO\n"
        "::end\n",
        encoding="utf-8",
    )

    engine = SkillEngine(agent_role="orchestrator")
    engine.load_file(og_file)
    assert engine.get_node("shared_info") is not None, "fixture must index shared_info"
    assert engine.get_node("orch_only") is not None, "fixture must index orch_only"
    leases = LeaseManager()
    acquired, _ = leases.acquire("other-agent", ["projects/billing"])
    assert acquired

    seen_search_outputs: list[str] = []

    class _ProbeSkillLLM:
        model = "probe-skill"

        def __init__(self) -> None:
            self._called = False

        def generate(self, **_kw: Any) -> LLMResponse:
            return LLMResponse(content="done")

        def generate_stream(self, **kw: Any) -> Generator[str, None, LLMResponse]:
            msgs = kw.get("messages", [])
            if not self._called:
                self._called = True
                return LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="s1",
                            name="search_skills",
                            input={"query": "shared-info-token secret-orch-token"},
                        )
                    ],
                )
            for msg in msgs:
                if isinstance(msg.content, list):
                    for block in msg.content:
                        if isinstance(block, dict) and block.get("type") == "tool_result":
                            seen_search_outputs.append(str(block.get("content", "")))
            yield "checked"
            return LLMResponse(content="checked")

    registry = ToolRegistry()
    register_og_tools(registry, engine)
    register_delegation_tools(
        registry,
        sub_agent_llm=_ProbeSkillLLM(),
        skill_engine=engine,
        lease_manager=leases,
    )

    parallel_fn = registry._tools["delegate_parallel_tasks"]
    raw = parallel_fn(
        tasks=[
            {"role": "analyst", "task": "search skills"},
            {
                "role": "coder",
                "task": "write billing",
                "write_targets": ["projects/billing/invoice.py"],
            },
        ]
    )
    parsed = json.loads(raw)
    by_role = {item["role"]: item for item in parsed["results"]}

    assert seen_search_outputs, "Expected sub-agent to call search_skills"
    assert any("shared_info" in out for out in seen_search_outputs), (
        f"Positive control failed: role-scoped search_skills did not find shared_info: "
        f"{seen_search_outputs}"
    )
    assert all("orch_only" not in out for out in seen_search_outputs), (
        f"Parallel sub-agent leaked orchestrator-scoped skill node: {seen_search_outputs}"
    )
    assert "Delegation blocked" in by_role["coder"]["output"], (
        f"Expected LeaseManager conflict block, got: {by_role['coder']}"
    )


def test_delegate_parallel_tasks_forwards_model_and_write_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each parallel task must receive its own model and write_targets through the single path."""
    seen: list[dict[str, Any]] = []
    started: list[dict[str, Any]] = []

    class _RecordingRuntime:
        def __init__(self, **kwargs: Any) -> None:
            self._role = str(kwargs["role"])
            self._task = str(kwargs["task"])
            seen.append(kwargs)

        def run(self) -> SubAgentReport:
            return SubAgentReport(
                status=SubAgentStatus.SUCCESS,
                summary="done",
                role=self._role,
                task=self._task,
            )

    monkeypatch.setattr("hachi.tools.delegation_tools.SubAgentRuntime", _RecordingRuntime)

    def capture(name: str, data: dict[str, Any]) -> None:
        if name == "delegation_start":
            started.append(data)

    registry = ToolRegistry()
    register_delegation_tools(registry, on_event=capture, sub_agent_llm=object())
    parallel_fn = registry._tools["delegate_parallel_tasks"]
    raw = parallel_fn(
        tasks=[
            {
                "role": "analyst",
                "task": "first",
                "write_targets": ["projects/a"],
                "model": "model-first",
            },
            {"role": "coder", "task": "second", "model": "model-second"},
        ]
    )

    results = json.loads(raw)["results"]
    assert [item["status"] for item in results] == ["ok", "ok"]
    assert {item["role"]: item["model"] for item in seen} == {
        "analyst": "model-first",
        "coder": "model-second",
    }
    assert {event["role"]: event["write_targets"] for event in started} == {
        "analyst": ["projects/a"],
        "coder": [],
    }


def test_stopped_sub_agent_is_error_and_saves_no_fact() -> None:
    """A cancelled sub-agent must report ERROR so its partial answer is not saved as a fact."""
    stop = threading.Event()

    class _PartialThenStopLLM:
        model = "partial"

        def generate(self, **_kw: Any) -> LLMResponse:
            return LLMResponse(content="done")

        def generate_stream(self, **_kw: Any) -> Generator[str, None, LLMResponse]:
            yield "This partial answer is long enough to be saved as a fact. "
            yield "This second chunk never arrives."
            return LLMResponse(content="done")

    def stop_on_first_delta(name: str, _data: dict[str, Any]) -> None:
        if name == "text_delta":
            stop.set()

    memory = InMemoryProvider()
    delegate = _make_delegate_task(
        ToolRegistry(),
        on_event=stop_on_first_delta,
        memory=memory,
        sub_agent_llm=_PartialThenStopLLM(),
    )
    with stoppable_by(stop):
        result = delegate("analyst", "write a long answer")

    assert "Status: error" in result
    assert "[CANCELLED]" in result
    assert memory.search("partial") == []
