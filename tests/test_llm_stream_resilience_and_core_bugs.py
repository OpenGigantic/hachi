"""Regression tests for Wave 1 PR 7 (BB-365): LLM resilience, vision, dotenv, memory, and OG."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

from hachi.core.llm import (
    AnthropicClient,
    BaseLLMClient,
    Capability,
    LLMResponse,
    Message,
    ModelDescriptor,
    ModelRegistry,
    ModelRouter,
    OpenAICompatibleClient,
    RoutingPolicy,
    TokenUsage,
    ToolCall,
    UnconfiguredLLMClient,
    create_llm_client,
)
from hachi.core.llm._client import drain_stream
from hachi.core.memory import MemoryWriter, extract_facts
from hachi.core.resilience import (
    HealthRecorder,
    ResilientClient,
    RetryPolicy,
    _is_transient,
    resilient_call,
)
from hachi.og_engine.engine import SkillEngine


class _RecordingClient(BaseLLMClient):
    """Minimal test double tracking generate and generate_stream calls."""

    def __init__(
        self,
        responses: list[LLMResponse | Exception],
        model: str,
        *,
        supports_vision: bool = False,
    ) -> None:
        self._responses = list(responses)
        self.model = model
        self.generate_calls = 0
        self.stream_calls = 0
        self._supports_vision = supports_vision

    @property
    def supports_vision(self) -> bool:
        """Return the configured vision capability for this test double."""
        return self._supports_vision

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        self.generate_calls += 1
        item = self._responses.pop(0) if self._responses else LLMResponse(content="ok")
        if isinstance(item, Exception):
            raise item
        return item

    def generate_stream(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,
    ) -> Generator[str, None, LLMResponse]:
        self.stream_calls += 1
        resp = self.generate(messages, system_prompt, tools, dynamic_system)
        if resp.content:
            yield resp.content
        return resp


class _StatusError(Exception):
    """Error carrying an HTTP status code."""

    def __init__(self, status_code: int, message: str = "http error") -> None:
        super().__init__(message)
        self.status_code = status_code


def test_resilient_generate_stream_checks_circuit_breaker_and_fails_over() -> None:
    """Open breaker skips primary in generate_stream and fails over cleanly."""
    policy = RetryPolicy(max_attempts=1, backoff_base_s=0.0, breaker_threshold=1)
    primary_rec = HealthRecorder("primary", policy)
    primary_rec.record_failure()  # Opens primary breaker immediately.
    fallback_rec = HealthRecorder("fallback", policy)

    primary = _RecordingClient([LLMResponse(content="should-not-run")], model="primary-model")
    fallback = _RecordingClient(
        [LLMResponse(content="from-fallback")],
        model="fallback-model",
        supports_vision=True,
    )
    client = ResilientClient(
        inner=primary,
        policy=policy,
        recorder=primary_rec,
        fallbacks=[(fallback, fallback_rec)],
    )

    chunks, resp = drain_stream(client.generate_stream([Message(role="user", content="hi")]))
    assert primary.stream_calls == 0
    assert primary.generate_calls == 0
    assert fallback.generate_calls == 1
    assert chunks == ["from-fallback"]
    assert resp.content == "from-fallback"
    assert client.model == "fallback-model"
    assert client.supports_vision is True

    no_fb = ResilientClient(inner=primary, policy=policy, recorder=primary_rec)
    with pytest.raises(RuntimeError, match="circuit breaker is open"):
        drain_stream(no_fb.generate_stream([Message(role="user", content="hi")]))
    assert primary.stream_calls == 0


def test_resilient_client_handles_529_jitter_and_fallback_model_tracking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Anthropic 529 is transient, retry sleep applies jitter, and model tracks active client."""
    assert _is_transient(_StatusError(529, "overloaded"))

    slept: list[float] = []
    monkeypatch.setattr("hachi.core.resilience.time.sleep", slept.append)
    monkeypatch.setattr("hachi.core.resilience.random.uniform", lambda _a, _b: 1.25)

    attempts = [0]

    def _flaky() -> str:
        attempts[0] += 1
        if attempts[0] == 1:
            raise _StatusError(529, "overloaded")
        return "recovered"

    policy = RetryPolicy(max_attempts=2, backoff_base_s=1.0)
    assert resilient_call(_flaky, policy, HealthRecorder("anth", policy)) == "recovered"
    assert slept == [1.25]

    chain_policy = RetryPolicy(max_attempts=1, backoff_base_s=0.0, breaker_threshold=5)
    primary = _RecordingClient(
        [_StatusError(529, "down"), LLMResponse(content="primary-back")],
        model="primary-model",
        supports_vision=False,
    )
    fallback = _RecordingClient(
        [LLMResponse(content="fb-reply")],
        model="fallback-model",
        supports_vision=True,
    )
    client = ResilientClient(
        inner=primary,
        policy=chain_policy,
        recorder=HealthRecorder("primary", chain_policy),
        fallbacks=[(fallback, HealthRecorder("fallback", chain_policy))],
    )

    resp1 = client.generate([Message(role="user", content="first")])
    assert resp1.content == "fb-reply"
    assert client.model == "fallback-model"
    assert client.supports_vision is True

    resp2 = client.generate([Message(role="user", content="second")])
    assert resp2.content == "primary-back"
    assert client.model == "primary-model"
    assert client.supports_vision is False


def test_timeout_policy_propagates_to_clients_and_anthropic_defaults_to_60s(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AnthropicClient defaults to 60s and RetryPolicy.timeout_s flows to constructed clients."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    default_anth = AnthropicClient(api_key="test-key", model="claude-haiku-4-5")
    assert default_anth.client.timeout == 60.0

    custom_anth = create_llm_client(
        {"kind": "anthropic", "model": "claude-haiku-4-5", "timeout": 12.5},
        secret_store=None,
    )
    assert isinstance(custom_anth, AnthropicClient)
    assert custom_anth.client.timeout == 12.5

    custom_oai = create_llm_client(
        {
            "kind": "openai-compatible",
            "base_url": "http://127.0.0.1:9",
            "model": "gpt-4o",
            "timeout": 15.0,
        }
    )
    assert isinstance(custom_oai, OpenAICompatibleClient)
    try:
        assert custom_oai._http.timeout.read == 15.0
    finally:
        custom_oai.close()

    desc = ModelDescriptor(
        id="gpt-4o",
        provider="openai-compatible",
        capabilities=frozenset({Capability.REASONING, Capability.VISION}),
        context_window=128000,
        max_output=4096,
    )
    reg = ModelRegistry()
    reg.register(desc)
    router = ModelRouter(
        registry=reg,
        providers=None,
        policy=RoutingPolicy(default_model="gpt-4o"),
        resilience=RetryPolicy(timeout_s=19.5),
    )
    built = router._build_client(desc)
    assert isinstance(built, OpenAICompatibleClient)
    try:
        assert built._http.timeout.read == 19.5
    finally:
        built.close()


def test_clients_override_supports_vision_and_openai_adapts_image_blocks() -> None:
    """Concrete clients report vision capability and OpenAI adapter preserves image blocks."""
    anth = AnthropicClient(api_key="test-key", model="claude-sonnet-4-6")
    assert anth.supports_vision is True

    oai_vision = OpenAICompatibleClient(base_url="http://127.0.0.1:9", model="gpt-4o")
    oai_text = OpenAICompatibleClient(base_url="http://127.0.0.1:9", model="text-only-unknown")
    try:
        assert oai_vision.supports_vision is True
        assert oai_text.supports_vision is False
    finally:
        oai_vision.close()
        oai_text.close()

    messages = [
        Message(
            role="user",
            content=[
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"},
                },
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,REVG"}},
                {"type": "text", "text": "Describe both images."},
            ],
        )
    ]
    adapted = OpenAICompatibleClient._adapt_messages(messages)
    assert len(adapted) == 1
    assert adapted[0]["role"] == "user"
    assert adapted[0]["content"] == [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,REVG"}},
        {"type": "text", "text": "Describe both images."},
    ]


def test_extract_facts_runs_without_anthropic_api_key_for_configured_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """extract_facts works for OpenAI/Gemini/Ollama clients without ANTHROPIC_API_KEY."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    class _OpenAIStyleModel:
        model = "gpt-4o-mini"

        def generate(self, **_kwargs: object) -> LLMResponse:
            call = ToolCall(
                id="call_1",
                name="extract_memory_nodes",
                input={
                    "nodes": [
                        {
                            "name": "preferred-shell",
                            "role": "preference",
                            "dense": "The user prefers fish shell for daily work.",
                            "keywords": ["fish", "shell"],
                        }
                    ]
                },
            )
            return LLMResponse(
                tool_calls=[call], usage=TokenUsage(input_tokens=10, output_tokens=5)
            )

    writer = MemoryWriter(memory_dir=tmp_path / "memory")
    result = extract_facts(
        "User: I switched to fish shell for all my terminals. Assistant: Noted.",
        llm_client=_OpenAIStyleModel(),
        memory_writer=writer,
    )
    assert result == "extracted_typed:1"

    skipped = extract_facts(
        "User: I switched to fish shell for all my terminals. Assistant: Noted.",
        llm_client=UnconfiguredLLMClient("no key"),
        memory_writer=writer,
    )
    assert skipped == "skipped:no_api_key"


def test_upsert_and_import_skill_hot_reload_replaces_existing_node_without_collision(
    tmp_path: Path,
) -> None:
    """Refining or re-importing a skill updates the live index instead of colliding."""
    engine = SkillEngine()
    engine.load_directory(tmp_path)

    r1 = engine.upsert_skill(
        name="deploy_thing",
        keywords=["deploy"],
        dense="deploy|v1",
        full="Original instructions.",
        reason="v1",
    )
    assert r1["status"] == "created"

    r2 = engine.upsert_skill(
        name="deploy_thing",
        keywords=["deploy", "rollback"],
        dense="deploy|rollback|v2",
        full="Updated instructions with rollback.",
        reason="v2",
    )
    assert r2["status"] == "updated"
    assert engine.failed_files == []
    node = engine.get_node("deploy_thing")
    assert node is not None
    assert node.dense == "deploy|rollback|v2"
    assert any(hit["name"] == "deploy_thing" for hit in engine.search("rollback"))

    md_path = tmp_path / "SKILL.md"
    md_path.write_text(
        "---\nname: helper_md\ndescription: First version\n---\nBody one.\n", encoding="utf-8"
    )
    engine.import_skill_md(md_path)
    md_path.write_text(
        "---\nname: helper_md\ndescription: Second version\n---\nBody two.\n", encoding="utf-8"
    )
    engine.import_skill_md(md_path)
    assert engine.failed_files == []
    imported = engine.get_node("helper_md")
    assert imported is not None
    assert "Body two." in imported.full

    # Distinct files defining the same stem:name still record a collision.
    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    dir_a.mkdir()
    dir_b.mkdir()
    og_text = (
        "::meta\n  title: Dup\n  version: 1.0.0\n\n"
        "::index\n  dup_node | skill | all | 1.0 | dup\n\n"
        "::node[dup_node]\n  ->[:role=skill]\n  ->[:scope=all]\n  ->[:keywords=dup]\n"
        "::dense\n  dup|node\n"
    )
    (dir_a / "same.og").write_text(og_text, encoding="utf-8")
    (dir_b / "same.og").write_text(og_text, encoding="utf-8")
    engine.load_file(dir_a / "same.og")
    engine.load_file(dir_b / "same.og")
    assert any("collision:" in reason for _, reason in engine.failed_files)


def test_graph_mixin_enforces_agent_role_visibility(tmp_path: Path) -> None:
    """Graph metadata, changelog, traverse hints, and dependencies enforce _is_visible."""
    secret_file = tmp_path / "orchestrator_only.og"
    secret_file.write_text(
        "::meta\n"
        "  title: Secret\n"
        "  version: 1.0.0\n"
        "\n"
        "::index\n"
        "  secret_rule | rule | orchestrator | 1.0 | secret\n"
        "\n"
        "::changelog\n"
        "  2026-01-01 | added | node[secret_rule] | initial\n"
        "\n"
        "::node[secret_rule]\n"
        "->[:role=rule]\n"
        "->[:scope=orchestrator]\n"
        "->[:keywords=secret, internal]\n"
        "::traverse\n"
        "priority: high\n"
        "::dense\n"
        "internal|orchestrator|policy\n",
        encoding="utf-8",
    )
    public_file = tmp_path / "public_skill.og"
    public_file.write_text(
        "::meta\n"
        "  title: Public\n"
        "  version: 1.0.0\n"
        "\n"
        "::index\n"
        "  public_task | skill | all | 1.0 | public\n"
        "\n"
        "::node[public_task]\n"
        "->[:role=skill]\n"
        "->[:scope=all]\n"
        "->[:keywords=public]\n"
        "->[:requires=secret_rule]\n"
        "::dense\n"
        "public|task\n",
        encoding="utf-8",
    )

    analyst = SkillEngine(agent_role="analyst")
    analyst.load_directory(tmp_path)

    assert analyst.get_node_changelog("secret_rule") is None
    assert analyst.get_traverse_hints("secret_rule") is None
    assert analyst.get_dependency_chain("secret_rule") is None
    assert analyst.get_file_index(str(secret_file)) == ""
    assert analyst.get_file_meta(str(secret_file)) is None
    assert analyst.get_file_changelog(str(secret_file)) == []

    pub_chain = analyst.get_dependency_chain("public_task")
    assert pub_chain is not None
    assert pub_chain["direct"] == []
    assert pub_chain["missing"] == []
    assert "secret_rule" not in pub_chain["chain"]

    graph = analyst.get_skill_graph()
    assert all("secret_rule" not in edge for edge in graph["edges"])
    assert "secret_rule" not in graph["missing"]

    orch = SkillEngine(agent_role="orchestrator")
    orch.load_directory(tmp_path)
    assert orch.get_node_changelog("secret_rule") is not None
    assert orch.get_traverse_hints("secret_rule") == {
        "name": "secret_rule",
        "traverse": {"priority": "high"},
    }
    assert orch.get_file_meta(str(secret_file)) is not None
    assert orch.get_file_changelog(str(secret_file)) != []


def test_mixed_scope_file_hides_restricted_metadata_and_changelog(tmp_path: Path) -> None:
    """A mixed-scope file must not expose hidden node metadata or changelog entries."""
    mixed_file = tmp_path / "mixed.og"
    mixed_file.write_text(
        "::meta\n"
        "  title: Mixed\n"
        "  version: 1.0.0\n"
        "  updated: 2026-01-05\n"
        "\n"
        "::index\n"
        "  public_task | skill | all | 1.0 | public\n"
        "  secret_rule | rule | orchestrator | 1.0 | secret\n"
        "\n"
        "::changelog\n"
        "  2026-01-01 | added | node[secret_rule] | secret change\n"
        "  2026-01-02 | added | node[public_task] | public change\n"
        "\n"
        "::node[public_task]\n"
        "->[:role=skill]\n"
        "->[:scope=all]\n"
        "->[:keywords=public]\n"
        "::dense\n"
        "public|task\n"
        "\n"
        "::node[secret_rule]\n"
        "->[:role=rule]\n"
        "->[:scope=orchestrator]\n"
        "->[:keywords=secret]\n"
        "::dense\n"
        "secret|policy\n",
        encoding="utf-8",
    )

    analyst = SkillEngine(agent_role="analyst")
    analyst.load_directory(tmp_path)
    assert analyst.get_file_meta(str(mixed_file)) is None
    assert [e["target"] for e in analyst.get_file_changelog(str(mixed_file))] == [
        "node[public_task]"
    ]
    node_changelog = analyst.get_node_changelog("public_task")
    assert node_changelog is not None
    assert [e["target"] for e in node_changelog["changelog"]] == ["node[public_task]"]
    index = analyst.get_file_index(str(mixed_file))
    assert "public_task" in index
    assert "secret_rule" not in index
    assert analyst.get_node("secret_rule") is None

    orch = SkillEngine(agent_role="orchestrator")
    orch.load_directory(tmp_path)
    assert orch.get_file_meta(str(mixed_file)) is not None
    assert {e["target"] for e in orch.get_file_changelog(str(mixed_file))} == {
        "node[secret_rule]",
        "node[public_task]",
    }
