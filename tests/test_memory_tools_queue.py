from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hachi.core.llm import Message
from hachi.core.memory import (
    FTS5MemoryProvider,
    InMemoryProvider,
    MemoryIndex,
    MemoryManager,
    MemoryNode,
    MemoryWriter,
)
from hachi.gateway.orchestrator import AgentSession
from hachi.jobs import InMemoryJobQueue, JobRegistry, JobWorker


class _PrefetchProvider(InMemoryProvider):
    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        return [{"content": f"prefetch:{query}", "raw_content": f"prefetch:{query}"}]


class _SnapshotProvider(InMemoryProvider):
    def __init__(self) -> None:
        super().__init__()
        self.user_snapshot = ""

    def read_memory_snapshot(self) -> str:
        if not self.user_snapshot:
            return ""
        return "## User Profile\n- [name] " + self.user_snapshot


class _LoopStub:
    def __init__(self) -> None:
        self.base_system_prompt = "base"
        self.turn_prompts: list[str] = []

    def add_user_message(self, _text: str) -> None:
        return

    def run(self, turn_context):
        self.turn_prompts.append(turn_context.system_prompt)
        return "ok"


def test_sync_turn_rapid_enqueues_are_processed_once_each(tmp_path: Path) -> None:
    # sync_turn enqueues handler_name="extract_fact" (durable path).
    # The worker needs a registry; we inject a fake handler to track invocations.
    queue = InMemoryJobQueue()
    memory = MemoryManager(job_queue=queue)
    memory.set_memory_writer(MemoryWriter(memory_dir=tmp_path / "memory"))

    processed: list[str] = []

    def _fake_handler(
        session_id: str = "",
        text: str = "",
        **_kwargs,
    ) -> str:
        processed.append(text)
        return "extracted:0"

    registry = JobRegistry()
    registry.register("extract_fact", _fake_handler)

    for idx in range(30):
        memory.sync_turn(
            user_content=f"User turn {idx} wants stable memory extraction.",
            assistant_content=f"Assistant response {idx} with meaningful context.",
        )

    worker = JobWorker(queue, registry=registry)
    while worker.execute_one():
        continue

    assert len(processed) == 30
    assert len(set(processed)) == 30


def test_prefetch_queue_mid_drain_continues_without_duplicates() -> None:
    queue = InMemoryJobQueue()
    memory = MemoryManager(job_queue=queue)
    session = AgentSession(
        loop=SimpleNamespace(base_system_prompt=""),
        skill_engine=SimpleNamespace(),
        memory=memory,
        integrations=SimpleNamespace(shutdown=lambda: None),
        mcp_manager=SimpleNamespace(server_count=0, shutdown=lambda: None),
        permission_gate=SimpleNamespace(),
        model_name="test-model",
        job_queue=queue,
    )
    session.set_memory_provider(_PrefetchProvider())

    for idx in range(8):
        session._enqueue_prefetch_job(f"q{idx}", turn_id=f"turn-{idx}")

    assert session._job_worker is not None
    assert session._job_worker.execute_one() is True

    second_worker = JobWorker(queue, on_job_event=session._emit_event)
    while second_worker.execute_one():
        continue

    latest = session._pop_prefetch()
    assert latest
    assert latest[0]["content"] == "prefetch:q7"
    assert session._pop_prefetch() == []


def test_chat_refreshes_memory_snapshot_each_turn() -> None:
    loop = _LoopStub()
    memory = MemoryManager()
    provider = _SnapshotProvider()

    session = AgentSession(
        loop=loop,
        skill_engine=SimpleNamespace(),
        memory=memory,
        integrations=SimpleNamespace(shutdown=lambda: None),
        mcp_manager=SimpleNamespace(server_count=0, shutdown=lambda: None),
        permission_gate=SimpleNamespace(),
        model_name="test-model",
    )
    session.set_memory_provider(provider)

    provider.user_snapshot = "User's name is Chuck"
    session.chat("hello")

    provider.user_snapshot = "User's name is Charlie"
    session.chat("hello again")

    assert len(loop.turn_prompts) == 2
    assert "User's name is Chuck" in loop.turn_prompts[0]
    assert "User's name is Charlie" in loop.turn_prompts[1]


def test_a_fact_that_is_saved_during_a_chat_leaves_the_cached_prompt_alone(tmp_path: Path) -> None:
    """BB-914: the provider can only read a chat from its cache if nothing before it changes."""
    index = MemoryIndex(tmp_path / "memory", tmp_path / "index.db")
    writer = MemoryWriter(tmp_path / "memory", graph_index=index)
    provider = FTS5MemoryProvider()
    provider.attach_memory_files(index, writer)
    memory = MemoryManager()
    turns: list[Any] = []

    def _answer(turn_context: Any) -> str:
        turns.append(turn_context)
        memory.add_message(Message(role="assistant", content="ok"))
        return "ok"

    session = AgentSession(
        loop=SimpleNamespace(
            base_system_prompt="base",
            add_user_message=lambda text: memory.add_message(Message(role="user", content=text)),
            run=_answer,
        ),
        skill_engine=SimpleNamespace(),
        memory=memory,
        integrations=SimpleNamespace(shutdown=lambda: None),
        mcp_manager=SimpleNamespace(server_count=0, shutdown=lambda: None),
        permission_gate=SimpleNamespace(),
        model_name="test-model",
    )
    session.set_memory_provider(provider)

    writer.write_nodes([MemoryNode(name="dog", role="preference", dense="The dog is Biscuit.")])
    session.chat("hello")
    writer.write_nodes([MemoryNode(name="city", role="preference", dense="The user is in Pune.")])
    session.chat("hello again")
    provider.delete("profile:dog")
    session.chat("and again")

    first, second, third = turns
    assert "Biscuit" in first.cacheable_system
    assert second.cacheable_system == first.cacheable_system
    assert "The user is in Pune." in second.dynamic_system
    assert "Biscuit" not in third.system_prompt
    assert "The user is in Pune." in third.cacheable_system
