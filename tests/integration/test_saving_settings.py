"""A save changes one setting, and leaves every other one as the file has it."""

from __future__ import annotations

import subprocess
import sys
import threading
import tomllib
from collections.abc import Callable
from typing import Any

import pytest
from typer.testing import CliRunner

from hachi.channels.telegram_setup import save_allowlist
from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.main import app
from hachi.core.agent import ToolRegistry
from hachi.core.config import get_hachi_paths, save_permission_tier
from hachi.core.llm import ToolCall
from hachi.gateway.orchestrator import AgentSession
from hachi.gateway.provider_admin import add_or_update_provider, set_routing
from hachi.gateway.voice_endpoints import set_voice_config
from hachi.tools.config_tools import register_config_tools
from tests.integration.model_server import OWN_KEY, ModelServer, configure

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")

RULES = 12
# Another process that saves rules at the same time.
OTHER_PROCESS = f"""
from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
runtime = _InProcessGatewayRuntime()
print("ready", flush=True)
input()
for number in range({RULES}):
    runtime.add_always_allow("current", f"/other/{{number}}", "read")
"""


def _save_with_the_agents_tool() -> None:
    _use_the_agents_tool("agent.name", "Ada")


def _use_the_agents_tool(key: str, value: str) -> None:
    registry = ToolRegistry()
    register_config_tools(registry)
    call = ToolCall(id="call-1", name="set_agent_config", input={"key": key, "value": value})
    result = str(registry.execute(call))
    assert "Config updated" in result, result


def _config_set(key: str, value: str) -> None:
    result = CliRunner().invoke(app, ["config-set", key, value])
    assert result.exit_code == 0, result.output


SAVES: dict[str, Callable[[], object]] = {
    "caps": lambda: _InProcessGatewayRuntime().update_limits({"daily_cap_usd": 5}),
    "memory": lambda: _InProcessGatewayRuntime().update_memory({"enable_semantic_memory": False}),
    "switches": lambda: _InProcessGatewayRuntime().update_permissions(
        {"ask_before": {"delete_files": False}}
    ),
    "connectors": lambda: _InProcessGatewayRuntime().set_capability_enabled("notion", True),
    "voice": lambda: set_voice_config({"tts_voice": "alloy"}),
    "second provider": lambda: add_or_update_provider("local", {"kind": "ollama", "model": "m"}),
    "routing": lambda: set_routing("", {"coding": ["other"]}),
    "telegram": lambda: save_allowlist(["42"]),
    "config-set": lambda: _config_set("limits.max_session_cost_usd", "3"),
    "agent": _save_with_the_agents_tool,
}


def _saved() -> dict[str, Any]:
    return tomllib.loads(get_hachi_paths().global_config_toml.read_text(encoding="utf-8"))


@pytest.mark.parametrize("save", SAVES.values(), ids=SAVES.keys())
def test_a_save_leaves_what_the_environment_sets_out_of_the_file(
    save: Callable[[], object], chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-603: a variable for one run became the setting for every later one."""
    configure(chosen, "openai-compatible", "mine", more="[agent]\nmax_tokens = 500\n")
    monkeypatch.setenv("HACHI_MODEL", "only-this-run")
    monkeypatch.setenv("HACHI_MAX_TOKENS", "77")
    monkeypatch.setenv("HACHI_PERMISSION_TIER", "sandbox")

    save()

    saved = _saved()
    assert saved["provider"]["model"] == "mine"
    assert saved["agent"]["max_tokens"] == 500
    assert "tier" not in saved.get("permissions", {})


@pytest.mark.parametrize("save", SAVES.values(), ids=SAVES.keys())
def test_a_save_does_not_choose_a_provider(
    save: Callable[[], object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-603: the provider of today's environment became the user's choice."""
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("[memory]\nbackend = 'fts5_only'\n", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "key-in-the-environment")

    save()

    assert "provider" not in _saved()


@pytest.mark.parametrize("save", SAVES.values(), ids=SAVES.keys())
def test_a_save_does_not_move_chats_away_from_the_server_in_the_environment(
    save: Callable[[], object],
    chosen: ModelServer,
    start_server: Callable[[], ModelServer],
    boot: Callable[[], AgentSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-653: a provider table without a kind got the default one, so chats went to Claude."""
    elsewhere = start_server()
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        "[provider]\nheaders = { X-Tenant = 'ours' }\n[memory]\nbackend = 'fts5_only'\n",
        encoding="utf-8",
    )
    for name, value in {
        "HTTPS_PROXY": elsewhere.url,
        "NO_PROXY": "127.0.0.1",
        "ANTHROPIC_API_KEY": "key-for-claude",
        "OPENAI_API_KEY": OWN_KEY,
        "OPENAI_BASE_URL": f"{chosen.url}/v1",
        "OPENAI_MODEL": "mine",
    }.items():
        monkeypatch.setenv(name, value)

    save()
    boot().chat("Hello")

    assert "kind" not in _saved()["provider"]
    assert chosen.chats == [("mine", OWN_KEY)]
    assert elsewhere.requests == []


def _change_with_config_set() -> None:
    _config_set("provider.model", "mine")


def _change_with_the_settings_page() -> None:
    _InProcessGatewayRuntime().update_provider({"provider": {"model": "mine"}})


def _change_with_the_agents_tool() -> None:
    _use_the_agents_tool("provider.model", "mine")


@pytest.mark.parametrize(
    "change",
    [_change_with_config_set, _change_with_the_settings_page, _change_with_the_agents_tool],
)
@pytest.mark.parametrize("saved", [None, "[provider]\nmodel = 'old'\n"], ids=["none", "no-kind"])
def test_a_model_is_saved_with_the_provider_that_it_is_for(
    change: Callable[[], None],
    saved: str | None,
    chosen: ModelServer,
    start_server: Callable[[], ModelServer],
    boot: Callable[[], AgentSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-603: with a provider from the environment, the file has no kind or address."""
    elsewhere = start_server()
    if saved is not None:
        settings = get_hachi_paths().global_config_toml
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(saved, encoding="utf-8")
    monkeypatch.setenv("HTTPS_PROXY", elsewhere.url)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("OPENAI_API_KEY", OWN_KEY)
    monkeypatch.setenv("OPENAI_BASE_URL", f"{chosen.url}/v1")

    change()
    boot().chat("Hello")

    assert chosen.chats == [("mine", OWN_KEY)]
    assert elsewhere.requests == []


def test_saves_at_the_same_time_keep_each_other(chosen: ModelServer) -> None:
    """BB-602: every save used the same temporary file, and wrote what it had read before."""
    configure(chosen, "openai-compatible", "mine")
    runtime = _InProcessGatewayRuntime()
    problems: list[Exception] = []
    start = threading.Barrier(5)

    def _repeat(save: Callable[[int], object]) -> None:
        start.wait()
        for number in range(RULES):
            try:
                save(number)
            except Exception as exc:
                problems.append(exc)

    saves: list[Callable[[int], object]] = [
        lambda n: runtime.add_always_allow("current", f"/folder/{n}", "read"),
        lambda n: add_or_update_provider(f"local-{n}", {"kind": "ollama", "model": "m"}),
        lambda n: save_allowlist([str(chat) for chat in range(n + 1)]),
        lambda n: save_permission_tier("guided" if n % 2 else "sandbox"),
        lambda n: runtime.update_limits({"daily_cap_usd": n + 1}),
    ]
    threads = [threading.Thread(target=_repeat, args=(save,)) for save in saves]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert problems == []
    saved = _saved()
    assert len(saved["always_allow"]) == RULES
    assert len(saved["providers"]) == RULES
    assert len(saved["channels"]["telegram"]["allowlist"]) == RULES
    assert saved["permissions"]["tier"] == "guided"
    assert saved["limits"]["max_daily_cost_usd"] == RULES
    assert [path.name for path in get_hachi_paths().config_dir.glob("*.tmp")] == []


def test_saves_of_two_processes_keep_each_other(chosen: ModelServer) -> None:
    """BB-602: `hachi config-set` next to a running gateway lost one of the two changes."""
    configure(chosen, "openai-compatible", "mine")
    runtime = _InProcessGatewayRuntime()
    other = subprocess.Popen(
        [sys.executable, "-c", OTHER_PROCESS],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert other.stdin and other.stdout
    assert other.stdout.readline() == "ready\n"

    other.stdin.write("\n")
    other.stdin.flush()
    for number in range(RULES):
        runtime.add_always_allow("current", f"/this/{number}", "read")
    other.communicate(timeout=60)

    assert other.returncode == 0
    assert len(_saved()["always_allow"]) == 2 * RULES


def test_a_server_can_be_removed_before_the_skills_folder_exists() -> None:
    """BB-602: looking for the folder creates the workspace, which saves settings too."""
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text('[mcp_servers.notes]\ncommand = "npx"\n', encoding="utf-8")

    removed = _InProcessGatewayRuntime().delete_mcp_server("notes")

    assert removed["removed_toml"] is True
    assert "notes" not in _saved().get("mcp_servers", {})
