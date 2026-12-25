"""Tests for opt-in turn-decision runtime configuration and failure handling."""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

import hachi.core.config._loader
import hachi.core.config._paths
import hachi.core.memory._backends
import hachi.gateway.orchestrator
import hachi.gateway.workspace
from hachi.core.agent import (
    ExecutionLoop,
    ModelResponseAction,
    PythonTurnBoundaries,
    SubAgentMemory,
    ToolRegistry,
    TurnBoundaryLimits,
    TurnDecisionRuntime,
)
from hachi.core.config import HachiPaths
from hachi.core.errors import ConfigError, TurnDecisionError
from hachi.core.eval.replay import ScriptedLLMClient
from hachi.core.llm import LLMResponse, ToolCall
from hachi.gateway.orchestrator import boot_agent
from hachi.gateway.shared_services import ProcessSharedServices


def _configure_isolated_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, write_settings: bool = True
) -> HachiPaths:
    """Point Hachi's path helpers at an isolated workspace under *tmp_path*."""
    paths = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    for module in (
        hachi.core.config._paths,
        hachi.core.config._loader,
        hachi.core.memory._backends,
        hachi.gateway.orchestrator,
        hachi.gateway.workspace,
    ):
        monkeypatch.setattr(module, "get_hachi_paths", lambda: paths)
    monkeypatch.setenv("HACHI_DISABLE_DOTENV_AUTOLOAD", "1")
    ProcessSharedServices.clear()
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    if write_settings:
        paths.global_config_toml.write_text('[memory]\nbackend = "fts5_only"\n', encoding="utf-8")
    return paths


def test_execution_loop_defaults_to_python_and_can_configure_native_chooser() -> None:
    """ExecutionLoop defaults to Python and delegates decisions to a configured runtime."""
    registry = ToolRegistry()
    tool_inputs: list[str] = []

    def echo_tool(text: str) -> str:
        tool_inputs.append(text)
        return f"echo:{text}"

    registry.register(
        {
            "name": "echo_tool",
            "description": "Echo text back.",
            "input_schema": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        },
        echo_tool,
    )
    client = ScriptedLLMClient(
        [
            LLMResponse(
                content="",
                stop_reason="tool_use",
                tool_calls=[ToolCall(id="tc-1", name="echo_tool", input={"text": "ping"})],
            ),
            LLMResponse(content="pong", stop_reason="end_turn"),
        ]
    )
    loop = ExecutionLoop(
        llm_client=client,
        registry=registry,
        memory=SubAgentMemory(),
        base_system_prompt="test-system",
    )
    try:
        assert loop.turn_decision_backend == "python"

        recorded_calls: list[tuple[bool, bool, str | None]] = []

        def _recording_chooser(
            *,
            has_text: bool,
            has_tool_calls: bool,
            stop_reason: str | None,
        ) -> ModelResponseAction:
            recorded_calls.append((has_text, has_tool_calls, stop_reason))
            if has_tool_calls:
                return ModelResponseAction.DISPATCH_TOOLS
            return ModelResponseAction.FINISH

        loop.configure_turn_decision(
            TurnDecisionRuntime(backend="native", choose_action=_recording_chooser)
        )
        assert loop.turn_decision_backend == "native"

        loop.add_user_message("run echo")
        output = loop.run(max_iterations=5)

        assert output == "pong"
        assert tool_inputs == ["ping"]
        assert recorded_calls == [
            (False, True, "tool_use"),
            (True, False, "end_turn"),
        ]
    finally:
        loop.shutdown()


def test_boot_agent_defaults_to_python_and_exposes_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """boot_agent defaults to the Python backend and exposes it on session and loop."""
    _configure_isolated_workspace(tmp_path, monkeypatch)
    monkeypatch.delenv("HACHI_TURN_DECISION_BACKEND", raising=False)

    session = boot_agent(session_id="sess-default-python")
    try:
        assert session.turn_decision_backend == "python"
        assert session.loop.turn_decision_backend == "python"
    finally:
        session.shutdown()
        ProcessSharedServices.clear()


def test_boot_agent_rejects_unavailable_native_backend_before_boot_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """boot_agent fails fast with opt-off guidance when native is requested without hachi_native."""
    paths = _configure_isolated_workspace(tmp_path, monkeypatch)
    monkeypatch.setenv("HACHI_TURN_DECISION_BACKEND", "native")
    monkeypatch.setitem(sys.modules, "hachi_native", None)

    try:
        with pytest.raises(ConfigError) as exc_info:
            boot_agent(session_id="sess-native-missing")

        message = str(exc_info.value)
        assert exc_info.value.code == "config.native_backend_unavailable"
        assert "HACHI_TURN_DECISION_BACKEND=python" in message
        assert "turn_decision_backend" in message
        assert not paths.sessions_db.exists()
    finally:
        ProcessSharedServices.clear()


def test_native_turn_failure_does_not_persist_fake_assistant_row_or_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mid-turn TurnDecisionError leaves no fake assistant row and resumes cleanly on Python."""
    _configure_isolated_workspace(tmp_path, monkeypatch)
    monkeypatch.delenv("HACHI_TURN_DECISION_BACKEND", raising=False)
    session_id = "sess-native-mid-turn-fail"
    tool_invoked = False

    def tracked_tool(**_kwargs: Any) -> str:
        nonlocal tool_invoked
        tool_invoked = True
        return "unexpected"

    def _failing_chooser(
        *,
        has_text: bool,
        has_tool_calls: bool,
        stop_reason: str | None,
    ) -> ModelResponseAction:
        raise TurnDecisionError("native backend failure mid-turn")

    session = boot_agent(session_id=session_id)
    try:
        session.loop.router = None
        session.loop.llm_client = ScriptedLLMClient(
            [LLMResponse(content="first reply", stop_reason="end_turn")]
        )
        assert session.chat("hello") == "first reply"

        session.loop.registry.register(
            {
                "name": "tracked_tool",
                "description": "Tracked test tool.",
                "input_schema": {"type": "object", "properties": {}},
            },
            tracked_tool,
        )
        failing_client = ScriptedLLMClient(
            [
                LLMResponse(
                    content="partial before decision",
                    stop_reason="tool_use",
                    tool_calls=[ToolCall(id="tc-fail", name="tracked_tool", input={})],
                )
            ]
        )
        session.loop.llm_client = failing_client
        session.loop.configure_turn_decision(
            TurnDecisionRuntime(backend="native", choose_action=_failing_chooser)
        )

        with pytest.raises(TurnDecisionError, match="native backend failure mid-turn"):
            session.chat("trigger failing turn")

        assert failing_client.calls == 1
        assert tool_invoked is False
        assistant_messages = [msg for msg in session.loop.memory.history if msg.role == "assistant"]
        assert len(assistant_messages) == 1
        assert session._session_store is not None
        assert session._session_id is not None
        persisted_session_id = session._session_id
        session._session_store.flush_sync()
        persisted = session._session_store.get_session_messages(persisted_session_id)
        assert [(row["role"], row["content"]) for row in persisted] == [
            ("user", "hello"),
            ("assistant", "first reply"),
        ]
    finally:
        session.shutdown()

    resumed = boot_agent(resume_session_id=persisted_session_id)
    try:
        assert resumed.turn_decision_backend == "python"
        assert resumed.resumed_transcript == [
            ("user", "hello"),
            ("assistant", "first reply"),
        ]
    finally:
        resumed.shutdown()
        ProcessSharedServices.clear()


def test_boot_agent_accepts_compatible_native_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """boot_agent resolves a compatible native backend once for the session."""
    _configure_isolated_workspace(tmp_path, monkeypatch)
    monkeypatch.setenv("HACHI_TURN_DECISION_BACKEND", "native")
    fake = ModuleType("hachi_native")

    def native_choose(*, has_text: bool, has_tool_calls: bool, stop_reason: str | None) -> str:
        if has_tool_calls:
            return "dispatch_tools"
        if not has_text:
            return "finish_empty"
        if stop_reason in {"max_tokens", "length"}:
            return "finish_truncated"
        return "finish"

    class _FakeBoundaryState:
        def __init__(self, **kwargs: object) -> None:
            self._inner = PythonTurnBoundaries(TurnBoundaryLimits(**kwargs))  # type: ignore[arg-type]

        @property
        def iterations(self) -> int:
            return self._inner.iterations

        def begin_iteration(self) -> str:
            return self._inner.begin_iteration().value

        def check_interrupt(self, **kwargs: object) -> str:
            return self._inner.check_interrupt(**kwargs).value  # type: ignore[arg-type]

        def check_pre_model_budget(self, **kwargs: object) -> str:
            return self._inner.check_pre_model_budget(**kwargs).value  # type: ignore[arg-type]

        def check_post_model_budget(self, **kwargs: object) -> str:
            return self._inner.check_post_model_budget(**kwargs).value  # type: ignore[arg-type]

    fake.choose_model_response_action = native_choose  # type: ignore[attr-defined]
    fake.TurnBoundaryState = _FakeBoundaryState  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "hachi_native", fake)

    session = boot_agent(session_id="sess-native-compatible")
    try:
        assert session.turn_decision_backend == "native"
        assert session.loop.turn_decision_backend == "native"
    finally:
        session.shutdown()
        ProcessSharedServices.clear()


def test_boot_agent_rejected_native_does_not_create_fresh_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rejected native selection on a fresh workspace leaves no settings or session file."""
    paths = _configure_isolated_workspace(tmp_path, monkeypatch, write_settings=False)
    monkeypatch.setenv("HACHI_TURN_DECISION_BACKEND", "native")
    monkeypatch.setitem(sys.modules, "hachi_native", None)

    try:
        with pytest.raises(ConfigError):
            boot_agent(session_id="sess-native-fresh-missing")
        assert not paths.global_config_toml.exists()
        assert not paths.sessions_db.exists()
    finally:
        ProcessSharedServices.clear()


def test_boot_agent_environment_native_does_not_persist_to_fresh_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A one-off env opt-in selects native for this session without writing it to disk."""
    paths = _configure_isolated_workspace(tmp_path, monkeypatch, write_settings=False)
    monkeypatch.setenv("HACHI_TURN_DECISION_BACKEND", "native")
    fake = ModuleType("hachi_native")

    def native_choose(*, has_text: bool, has_tool_calls: bool, stop_reason: str | None) -> str:
        if has_tool_calls:
            return "dispatch_tools"
        if not has_text:
            return "finish_empty"
        if stop_reason in {"max_tokens", "length"}:
            return "finish_truncated"
        return "finish"

    class _FakeBoundaryState:
        def __init__(self, **kwargs: object) -> None:
            self._inner = PythonTurnBoundaries(TurnBoundaryLimits(**kwargs))  # type: ignore[arg-type]

        @property
        def iterations(self) -> int:
            return self._inner.iterations

        def begin_iteration(self) -> str:
            return self._inner.begin_iteration().value

        def check_interrupt(self, **kwargs: object) -> str:
            return self._inner.check_interrupt(**kwargs).value  # type: ignore[arg-type]

        def check_pre_model_budget(self, **kwargs: object) -> str:
            return self._inner.check_pre_model_budget(**kwargs).value  # type: ignore[arg-type]

        def check_post_model_budget(self, **kwargs: object) -> str:
            return self._inner.check_post_model_budget(**kwargs).value  # type: ignore[arg-type]

    fake.choose_model_response_action = native_choose  # type: ignore[attr-defined]
    fake.TurnBoundaryState = _FakeBoundaryState  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "hachi_native", fake)

    session = boot_agent(session_id="sess-native-env-not-persisted")
    try:
        assert session.turn_decision_backend == "native"
    finally:
        session.shutdown()
        ProcessSharedServices.clear()

    assert paths.global_config_toml.exists()
    settings_text = paths.global_config_toml.read_text(encoding="utf-8")
    assert "[runtime]" not in settings_text
    assert "native" not in settings_text
