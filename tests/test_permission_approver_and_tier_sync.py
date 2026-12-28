"""Regression tests for RegistryApprover wiring, tier sync, and AskBefore rules (BB-357)."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from typer.testing import CliRunner

from hachi.core.agent import ExecutionLoop, ToolRegistry
from hachi.core.llm import BaseLLMClient, LLMResponse, Message, TokenUsage, ToolCall
from hachi.core.llm._cost import CostTracker
from hachi.core.security import (
    HandlerApprover,
    PermissionDecision,
    PermissionGate,
    PermissionRequest,
    PolicyApprover,
    RegistryApprover,
    generate_permissions_og,
    get_approval_registry,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


class _StubMemory:
    """Minimal in-memory conversation store for ExecutionLoop tests."""

    def __init__(self) -> None:
        self.history: list[Message] = []
        self.active_skill: str | None = None
        self.completed: list[tuple[str, str]] = []

    def add_message(self, msg: Message, *, may_shorten: bool = True) -> None:  # noqa: ARG002
        self.history.append(msg)

    def prepare_for_turn(self) -> Any:
        class _State:
            compacted = False
            old_skill = None
            tool_results_cleared = 0
            history_repaired = 0

        return _State()

    def complete_task(self, query: str, result: str) -> None:
        self.completed.append((query, result))


class _ScriptedLLM(BaseLLMClient):
    """Deterministic LLM client that replays a fixed list of responses."""

    def __init__(self, responses: list[LLMResponse], model: str = "claude-sonnet-4-6") -> None:
        self.model = model
        self._responses = list(responses)
        self._index = 0

    def generate(self, *args: Any, **kwargs: Any) -> LLMResponse:
        resp = self._responses[self._index]
        self._index += 1
        return resp

    def generate_stream(self, *args: Any, **kwargs: Any) -> Any:
        resp = self.generate(*args, **kwargs)
        if resp.content:
            yield resp.content
        return resp


def _patch_isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point PlatformDirs at an isolated workspace under *tmp_path*."""
    config_dir = tmp_path / "hachi_home"
    data_dir = tmp_path / "hachi_data"
    cache_dir = tmp_path / "hachi_cache"

    class _IsolatedDirs:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            self.user_config_path = str(config_dir)
            self.user_data_path = str(data_dir)
            self.user_cache_path = str(cache_dir)
            self.user_state_path = str(data_dir)

    monkeypatch.setenv("HACHI_DISABLE_DOTENV_AUTOLOAD", "1")
    monkeypatch.setattr("hachi.core.config._paths.PlatformDirs", _IsolatedDirs)
    return config_dir


class TestBootAgentApproverSelection:
    """boot_agent must wire RegistryApprover for gateway sessions."""

    def test_gateway_session_uses_registry_approver_bound_to_session_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hachi.gateway.orchestrator import boot_agent

        config_dir = _patch_isolated_home(tmp_path, monkeypatch)
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "settings.toml").write_text(
            '[permissions]\ntier = "guided"\n', encoding="utf-8"
        )

        session = boot_agent(session_id="sess-gw-approver-1")
        try:
            approver = getattr(session, "action_approver", None)
            assert isinstance(approver, RegistryApprover), (
                f"Expected RegistryApprover for gateway session, got {type(approver).__name__}"
            )
            assert approver._session_id == "sess-gw-approver-1"

            registry = get_approval_registry()
            result_box: list[tuple[bool, str]] = []

            def _worker() -> None:
                result_box.append(approver.require("send_email", "Send status report"))

            thread = threading.Thread(target=_worker, daemon=True)
            thread.start()

            req_id: str | None = None
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and req_id is None:
                for item in registry.list_pending():
                    if item.get("session_id") == "sess-gw-approver-1":
                        req_id = str(item["request_id"])
                        break
                time.sleep(0.01)

            assert req_id is not None, "Expected RegistryApprover to park request in registry"
            assert registry.resolve(
                req_id, PermissionDecision(action="approve", rationale="approved in test")
            )
            thread.join(timeout=2.0)
            assert result_box == [(True, "approved in test")]
        finally:
            session.shutdown()

    def test_headless_boot_without_session_id_uses_policy_approver(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hachi.gateway.orchestrator import boot_agent

        config_dir = _patch_isolated_home(tmp_path, monkeypatch)
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "settings.toml").write_text(
            '[permissions]\ntier = "guided"\n', encoding="utf-8"
        )

        session = boot_agent()
        try:
            approver = getattr(session, "action_approver", None)
            assert isinstance(approver, PolicyApprover)
        finally:
            session.shutdown()

    def test_tui_boot_with_handler_uses_handler_approver(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hachi.gateway.orchestrator import boot_agent

        config_dir = _patch_isolated_home(tmp_path, monkeypatch)
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "settings.toml").write_text(
            '[permissions]\ntier = "guided"\n', encoding="utf-8"
        )

        def _handler(_req: PermissionRequest) -> PermissionDecision:
            return PermissionDecision(action="approve", rationale="tui ok")

        session = boot_agent(on_permission_request=_handler, session_id="sess-tui-1")
        try:
            approver = getattr(session, "action_approver", None)
            assert isinstance(approver, HandlerApprover)
        finally:
            session.shutdown()


class TestPermissionsTierSync:
    """settings.toml permissions.tier and device-permissions.og must stay reconciled."""

    def test_boot_never_loosens_the_tier_when_the_files_disagree(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hachi.gateway.orchestrator import boot_agent

        config_dir = _patch_isolated_home(tmp_path, monkeypatch)
        config_dir.mkdir(parents=True, exist_ok=True)
        custom_dir = tmp_path / "my_projects"
        custom_dir.mkdir()

        og_file = config_dir / "device-permissions.og"
        og_file.write_text(
            generate_permissions_og("sandbox", custom_paths=[str(custom_dir)]),
            encoding="utf-8",
        )
        (config_dir / "settings.toml").write_text(
            '[permissions]\ntier = "guided"\n', encoding="utf-8"
        )

        session = boot_agent()
        try:
            assert session.permission_gate.tier == "sandbox"
            reloaded = PermissionGate(og_file)
            assert reloaded.tier == "sandbox"
            assert custom_dir.resolve() in reloaded.get_allowed_paths()
        finally:
            session.shutdown()

    def test_boot_creates_matching_og_when_missing_on_first_boot(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hachi.gateway.orchestrator import boot_agent

        config_dir = _patch_isolated_home(tmp_path, monkeypatch)
        config_dir.mkdir(parents=True, exist_ok=True)
        og_file = config_dir / "device-permissions.og"
        assert not og_file.exists()

        session = boot_agent()
        try:
            assert session.permission_gate.tier == "guided"
            assert og_file.exists()
            assert PermissionGate(og_file).tier == "guided"
        finally:
            session.shutdown()

    def test_boot_does_not_escalate_existing_og_when_settings_toml_was_absent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hachi.gateway.orchestrator import boot_agent

        config_dir = _patch_isolated_home(tmp_path, monkeypatch)
        config_dir.mkdir(parents=True, exist_ok=True)
        og_file = config_dir / "device-permissions.og"
        og_file.write_text(generate_permissions_og("sandbox"), encoding="utf-8")
        assert not (config_dir / "settings.toml").exists()

        session = boot_agent()
        try:
            assert session.permission_gate.tier == "sandbox"
            assert PermissionGate(og_file).tier == "sandbox"
        finally:
            session.shutdown()

    def test_cli_config_set_permissions_tier_syncs_og(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import typer

        from hachi.cli.commands.config import register

        config_dir = _patch_isolated_home(tmp_path, monkeypatch)
        config_dir.mkdir(parents=True, exist_ok=True)
        custom_dir = tmp_path / "docs_dir"
        custom_dir.mkdir()
        og_file = config_dir / "device-permissions.og"
        og_file.write_text(
            generate_permissions_og("sandbox", custom_paths=[str(custom_dir)]),
            encoding="utf-8",
        )
        (config_dir / "settings.toml").write_text(
            '[permissions]\ntier = "sandbox"\n', encoding="utf-8"
        )

        app = typer.Typer()
        register(app)
        runner = CliRunner()
        res = runner.invoke(app, ["config-set", "permissions.tier", "guided"])
        assert res.exit_code == 0, res.output

        reloaded = PermissionGate(og_file)
        assert reloaded.tier == "guided"
        assert custom_dir.resolve() in reloaded.get_allowed_paths()


class TestAskBeforeRuntimeEnforcement:
    """AskBeforeSettings flags must enforce confirmation prompts in ExecutionLoop."""

    def test_delete_files_prompts_and_respects_decision_and_toggle(self) -> None:
        from hachi.core.security import AskBeforePolicy

        executed: list[str] = []
        registry = ToolRegistry()
        registry.register(
            {
                "name": "run_terminal_command",
                "description": "Run terminal command",
                "input_schema": {
                    "type": "object",
                    "properties": {"command": {"type": "string"}},
                    "required": ["command"],
                },
            },
            lambda command: (executed.append(command), f"ran:{command}")[1],
            group="core",
        )

        seen_actions: list[str] = []

        def _deny_handler(req: PermissionRequest) -> PermissionDecision:
            seen_actions.append(req.tool)
            return PermissionDecision(action="deny", rationale="do not delete")

        llm = _ScriptedLLM(
            [
                LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="tc-del-1",
                            name="run_terminal_command",
                            input={"command": "rm notes.txt"},
                        )
                    ],
                ),
                LLMResponse(content="Done"),
            ]
        )
        loop = ExecutionLoop(
            llm_client=llm,
            registry=registry,
            memory=_StubMemory(),
        )
        loop.configure_ask_before(
            AskBeforePolicy(delete_files=True),
            HandlerApprover(_deny_handler, lambda *_a: None),
        )
        loop.run()
        assert seen_actions == ["delete_files"]
        assert executed == []

        # When delete_files=False, tool runs without prompting.
        seen_actions.clear()
        llm2 = _ScriptedLLM(
            [
                LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="tc-del-2",
                            name="run_terminal_command",
                            input={"command": "rm notes.txt"},
                        )
                    ],
                ),
                LLMResponse(content="Deleted"),
            ]
        )
        loop2 = ExecutionLoop(
            llm_client=llm2,
            registry=registry,
            memory=_StubMemory(),
        )
        loop2.configure_ask_before(
            AskBeforePolicy(delete_files=False),
            HandlerApprover(_deny_handler, lambda *_a: None),
        )
        loop2.run()
        assert seen_actions == []
        assert executed == ["rm notes.txt"]

    def test_network_egress_prompts_and_respects_decision_and_toggle(self) -> None:
        from hachi.core.security import AskBeforePolicy

        sent: list[str] = []
        registry = ToolRegistry()
        registry.register(
            {
                "name": "send_slack_message",
                "description": "Send Slack message",
                "input_schema": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            },
            lambda text: (sent.append(text), "sent")[1],
            group="core",
        )

        seen_actions: list[str] = []

        def _deny_handler(req: PermissionRequest) -> PermissionDecision:
            seen_actions.append(req.tool)
            return PermissionDecision(action="deny", rationale="no egress")

        def _approve_handler(req: PermissionRequest) -> PermissionDecision:
            seen_actions.append(req.tool)
            return PermissionDecision(action="approve", rationale="egress ok")

        llm_deny = _ScriptedLLM(
            [
                LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="tc-net-1",
                            name="send_slack_message",
                            input={"text": "hello"},
                        )
                    ],
                ),
                LLMResponse(content="Blocked"),
            ]
        )
        loop_deny = ExecutionLoop(
            llm_client=llm_deny,
            registry=registry,
            memory=_StubMemory(),
        )
        loop_deny.configure_ask_before(
            AskBeforePolicy(network_egress=True),
            HandlerApprover(_deny_handler, lambda *_a: None),
        )
        loop_deny.run()
        assert seen_actions == ["network_egress"]
        assert sent == []

        seen_actions.clear()
        llm_allow = _ScriptedLLM(
            [
                LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="tc-net-2",
                            name="send_slack_message",
                            input={"text": "hello approved"},
                        )
                    ],
                ),
                LLMResponse(content="Sent"),
            ]
        )
        loop_allow = ExecutionLoop(
            llm_client=llm_allow,
            registry=registry,
            memory=_StubMemory(),
        )
        loop_allow.configure_ask_before(
            AskBeforePolicy(network_egress=True),
            HandlerApprover(_approve_handler, lambda *_a: None),
        )
        loop_allow.run()
        assert seen_actions == ["network_egress"]
        assert sent == ["hello approved"]

    def test_spend_over_threshold_asks_before_exceeding_per_turn_cap(self) -> None:
        from hachi.core.security import AskBeforePolicy

        registry = ToolRegistry()
        registry.register(
            {
                "name": "ping",
                "description": "Ping",
                "input_schema": {"type": "object", "properties": {}},
            },
            lambda: "pong",
            group="core",
        )

        expensive_usage = TokenUsage(input_tokens=50_000, output_tokens=10_000)

        def _make_llm() -> _ScriptedLLM:
            return _ScriptedLLM(
                [
                    LLMResponse(
                        content="",
                        tool_calls=[ToolCall(id="tc-1", name="ping", input={})],
                        usage=expensive_usage,
                    ),
                    LLMResponse(
                        content="Finished after approval",
                        usage=TokenUsage(input_tokens=10, output_tokens=10),
                    ),
                ]
            )

        # 1. spend_over_threshold=True + denied -> stops with [BUDGET LIMIT REACHED]
        seen_deny: list[str] = []
        loop_deny = ExecutionLoop(
            llm_client=_make_llm(),
            registry=registry,
            memory=_StubMemory(),
            cost_tracker=CostTracker(),
            max_cost_per_turn=0.01,
        )
        loop_deny.configure_ask_before(
            AskBeforePolicy(spend_over_threshold=True),
            HandlerApprover(
                lambda req: (
                    seen_deny.append(req.tool),
                    PermissionDecision(action="deny", rationale="cap enforced"),
                )[1],
                lambda *_a: None,
            ),
        )
        out_deny = loop_deny.run()
        assert seen_deny == ["spend_over_threshold"]
        assert out_deny.startswith("[BUDGET LIMIT REACHED]")

        # 2. spend_over_threshold=True + approved -> continues and finishes turn
        seen_allow: list[str] = []
        loop_allow = ExecutionLoop(
            llm_client=_make_llm(),
            registry=registry,
            memory=_StubMemory(),
            cost_tracker=CostTracker(),
            max_cost_per_turn=0.01,
        )
        loop_allow.configure_ask_before(
            AskBeforePolicy(spend_over_threshold=True),
            HandlerApprover(
                lambda req: (
                    seen_allow.append(req.tool),
                    PermissionDecision(action="approve", rationale="keep going"),
                )[1],
                lambda *_a: None,
            ),
        )
        out_allow = loop_allow.run()
        assert seen_allow == ["spend_over_threshold"]
        assert out_allow == "Finished after approval"

        # 3. spend_over_threshold=True + PolicyApprover (no human) -> fails closed
        loop_headless = ExecutionLoop(
            llm_client=_make_llm(),
            registry=registry,
            memory=_StubMemory(),
            cost_tracker=CostTracker(),
            max_cost_per_turn=0.01,
        )
        loop_headless.configure_ask_before(
            AskBeforePolicy(spend_over_threshold=True),
            PolicyApprover("unrestricted"),
        )
        assert loop_headless.run().startswith("[BUDGET LIMIT REACHED]")

        # 4. spend_over_threshold=False -> proceeds silently without prompting
        seen_disabled: list[str] = []
        loop_disabled = ExecutionLoop(
            llm_client=_make_llm(),
            registry=registry,
            memory=_StubMemory(),
            cost_tracker=CostTracker(),
            max_cost_per_turn=0.01,
        )
        loop_disabled.configure_ask_before(
            AskBeforePolicy(spend_over_threshold=False),
            HandlerApprover(
                lambda req: (
                    seen_disabled.append(req.tool),
                    PermissionDecision(action="deny", rationale="should not be called"),
                )[1],
                lambda *_a: None,
            ),
        )
        with patch.object(registry, "execute", wraps=registry.execute):
            out_disabled = loop_disabled.run()
        assert seen_disabled == []
        assert out_disabled == "Finished after approval"
