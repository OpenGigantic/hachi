"""What starting Hachi does to the settings file, from a fresh home to a hand-written one."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli import first_run
from hachi.cli.main import app
from hachi.core.config import (
    HachiPaths,
    OnboardingService,
    get_hachi_paths,
    load_effective_config,
)
from hachi.core.security import PermissionGate, create_default_secret_store

REPO_ROOT = Path(__file__).resolve().parents[3]

runner = CliRunner()

PROVIDER_ENV = (
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_AI_API_KEY",
    "GROQ_API_KEY",
    "HACHI_CONFIG_STRICT",
    "HACHI_MODEL",
    "HACHI_PERMISSION_TIER",
    "OLLAMA_HOST",
    "OLLAMA_MODEL",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_MODEL",
    "OPENROUTER_API_KEY",
    "TOGETHER_API_KEY",
)

HAND_WRITTEN = """\
# My own settings.
[provider]
kind = "openai-compatible"
model = "sarvam-105b"
base_url = "https://models.example.test/v1"
api_key_env = "EXAMPLE_MODEL_KEY"

[permissions]
tier = "sandbox"
"""

KEYLESS_ENDPOINT = """\
[provider]
kind = "openai-compatible"
model = "local-model"
base_url = "http://127.0.0.1:1234/v1"
"""

# What Hachi wrote to a missing settings file before it left the provider out.
SEEDED_WITH_A_PROVIDER = """\
# Hachi user settings

[meta]
config_version = 1
imported_from_legacy = false

[provider]
kind = "anthropic"
model = "claude-haiku-4-5"
allowed_models = []

[provider.headers]

[permissions]
tier = "guided"
"""

START_COMMANDS = pytest.mark.parametrize(
    "command", [["serve", "--no-frontend"], ["gateway"], []], ids=["serve", "gateway", "tui"]
)


class _Machine:
    """A temporary home where a start stops right before the server or the TUI opens."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._monkeypatch = monkeypatch
        self.paths: HachiPaths = get_hachi_paths()
        self.wizard_runs = 0
        self.starts = 0
        self.install_ollama(installed=False)
        self.sit_at_terminal(present=False)
        monkeypatch.setattr("hachi.cli.wizard.run_setup_before_start", self._run_wizard)
        monkeypatch.setattr("hachi.cli.commands.gateway._start_serve_gateway", self._start)
        monkeypatch.setattr("hachi.cli.gateway_server._start_gateway_server", self._start)
        monkeypatch.setattr("hachi.cli.launch._launch_cockpit", self._open_tui)

    def _run_wizard(self, *_args: object) -> None:
        self.wizard_runs += 1

    def _start(self, *_args: object, **_kwargs: object) -> None:
        self.starts += 1
        raise OSError("the test stops here")

    def _open_tui(self, **_kwargs: object) -> None:
        self.starts += 1

    def install_ollama(self, *, installed: bool = True) -> None:
        """Put the ``ollama`` command on PATH, or take it away."""
        found = "/usr/local/bin/ollama" if installed else None
        self._monkeypatch.setattr(
            "shutil.which", lambda name, *_a, **_k: found if name == "ollama" else None
        )

    def sit_at_terminal(self, *, present: bool = True) -> None:
        """Say whether a person is at the terminal; they skip every prompt."""
        tty = SimpleNamespace(isatty=lambda: present)
        self._monkeypatch.setattr(first_run, "sys", SimpleNamespace(stdin=tty, stdout=tty))
        self._monkeypatch.setattr(first_run.Prompt, "ask", lambda *_a, choices, **_k: choices[-1])

    def write_settings(self, text: str) -> bytes:
        self.paths.config_dir.mkdir(parents=True, exist_ok=True)
        self.paths.global_config_toml.write_text(text, encoding="utf-8")
        return self.settings_bytes()

    def settings_bytes(self) -> bytes:
        return self.paths.global_config_toml.read_bytes()

    def settings(self) -> dict[str, dict[str, object]]:
        return tomllib.loads(self.paths.global_config_toml.read_text(encoding="utf-8"))

    def run(self, command: list[str]) -> Result:
        return runner.invoke(app, command, env={"COLUMNS": "200"})


@pytest.fixture
def machine(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> _Machine:
    for name in PROVIDER_ENV:
        monkeypatch.delenv(name, raising=False)
    return _Machine(monkeypatch)


# ── a provider in the settings file ─────────────────────────────────────────


@START_COMMANDS
@pytest.mark.parametrize("has_ollama", [False, True])
@pytest.mark.parametrize("at_terminal", [False, True])
def test_a_working_hand_written_provider_starts_unchanged(
    machine: _Machine,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    has_ollama: bool,
    at_terminal: bool,
) -> None:
    """BB-1347: setup replaced it with a detected or default provider."""
    monkeypatch.setenv("EXAMPLE_MODEL_KEY", "placeholder")
    machine.install_ollama(installed=has_ollama)
    machine.sit_at_terminal(present=at_terminal)
    before = machine.write_settings(HAND_WRITTEN)

    result = machine.run(command)

    assert machine.settings_bytes() == before
    assert machine.starts == 1, result.output
    assert machine.wizard_runs == 0


@START_COMMANDS
def test_a_hand_written_permission_tier_is_enforced_from_the_first_start(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    """BB-1347: setup raised a hand-written sandbox tier to guided."""
    monkeypatch.setenv("EXAMPLE_MODEL_KEY", "placeholder")
    machine.write_settings(HAND_WRITTEN)

    machine.run(command)

    assert machine.paths.permissions_file.exists()
    assert PermissionGate(machine.paths.permissions_file).tier == "sandbox"


def test_a_start_keeps_a_permissions_file_that_is_already_there(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMPLE_MODEL_KEY", "placeholder")
    machine.write_settings(HAND_WRITTEN)
    machine.paths.permissions_file.write_text("# edited by hand\n", encoding="utf-8")

    machine.run(["gateway"])

    assert machine.paths.permissions_file.read_text(encoding="utf-8") == "# edited by hand\n"


@pytest.mark.parametrize("key_setting", ["api_key_env", "api_key_ref"])
def test_a_key_in_the_secret_store_is_enough_to_start(machine: _Machine, key_setting: str) -> None:
    machine.install_ollama()
    before = machine.write_settings(HAND_WRITTEN.replace("api_key_env", key_setting))
    create_default_secret_store(paths=machine.paths).set("EXAMPLE_MODEL_KEY", "placeholder")

    result = machine.run(["gateway"])

    assert machine.settings_bytes() == before
    assert machine.starts == 1, result.output


@pytest.mark.parametrize("settings", ['[provider]\nkind = "ollama"\n', KEYLESS_ENDPOINT])
@pytest.mark.parametrize("at_terminal", [False, True])
def test_a_provider_that_needs_no_key_starts_unchanged(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, settings: str, at_terminal: bool
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "placeholder")
    machine.sit_at_terminal(present=at_terminal)
    before = machine.write_settings(settings)

    result = machine.run([])

    assert machine.settings_bytes() == before
    assert machine.starts == 1, result.output
    assert machine.wizard_runs == 0


def test_a_copy_of_the_example_settings_starts_unchanged(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")
    before = machine.write_settings(
        (REPO_ROOT / "settings.example.toml").read_text(encoding="utf-8")
    )

    result = machine.run(["gateway"])

    assert machine.settings_bytes() == before
    assert machine.starts == 1, result.output


def test_a_provider_section_without_a_kind_is_left_alone(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")
    before = machine.write_settings('[provider]\nmodel = "claude-sonnet-4-5"\n')

    result = machine.run(["gateway"])

    assert machine.settings_bytes() == before
    assert machine.starts == 1, result.output


@START_COMMANDS
@pytest.mark.parametrize("at_terminal", [False, True])
def test_a_missing_key_is_reported_for_the_configured_provider(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, command: list[str], at_terminal: bool
) -> None:
    """BB-1347: setup switched to another provider, and the report named that one."""
    monkeypatch.setenv("GROQ_API_KEY", "placeholder")
    machine.install_ollama()
    machine.sit_at_terminal(present=at_terminal)
    before = machine.write_settings(HAND_WRITTEN)

    result = machine.run(command)

    assert machine.settings_bytes() == before
    assert machine.starts == 0
    assert machine.wizard_runs == 0
    assert result.exit_code == 1
    assert "No API key found for openai-compatible" in result.output
    assert "hachi secrets --set EXAMPLE_MODEL_KEY=" in result.output
    assert ("Enter my openai-compatible API key now" in result.output) is at_terminal


@pytest.mark.parametrize("at_terminal", [False, True])
def test_a_provider_picked_in_the_wizard_survives_a_missing_key(
    machine: _Machine, at_terminal: bool
) -> None:
    """BB-1347: a start without the key in its environment switched the provider."""
    OnboardingService(paths=machine.paths).quick_setup(kind="anthropic")
    before = machine.settings_bytes()
    machine.install_ollama()
    machine.sit_at_terminal(present=at_terminal)

    result = machine.run(["gateway"])

    assert machine.settings_bytes() == before
    assert machine.wizard_runs == 0
    assert "No API key found for anthropic" in result.output


def test_a_project_provider_counts_as_configured(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    project = tmp_path / "project"
    local_settings = project / ".hachi" / "settings.toml"
    local_settings.parent.mkdir(parents=True)
    local_settings.write_text(HAND_WRITTEN, encoding="utf-8")
    monkeypatch.setenv("GROQ_API_KEY", "placeholder")
    monkeypatch.chdir(project)

    assert OnboardingService(paths=machine.paths).needs_setup(project_dir=project) is False
    machine.run(["gateway"])

    assert local_settings.read_text(encoding="utf-8") == HAND_WRITTEN


# ── a settings file Hachi can't use ─────────────────────────────────────────


@START_COMMANDS
@pytest.mark.parametrize("at_terminal", [False, True])
@pytest.mark.parametrize(
    ("settings", "problem"),
    [
        pytest.param(b'[provider\nkind = "groq"\n', "line 1", id="syntax"),
        pytest.param(b'[provider]\nkind = "\xff"\n', "utf-8", id="encoding"),
        pytest.param(b'[provider]\nkind = "openai"\n', "provider.kind", id="value"),
    ],
)
def test_an_unusable_settings_file_is_reported_and_kept(
    machine: _Machine,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    at_terminal: bool,
    settings: bytes,
    problem: str,
) -> None:
    """BB-1347: setup tried to write over it, and the start ended in a traceback."""
    monkeypatch.setenv("GROQ_API_KEY", "placeholder")
    machine.install_ollama()
    machine.sit_at_terminal(present=at_terminal)
    machine.write_settings("")
    machine.paths.global_config_toml.write_bytes(settings)

    result = machine.run(command)

    assert machine.settings_bytes() == settings
    assert machine.starts == 0
    assert machine.wizard_runs == 0
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1
    assert "settings.toml" in result.output
    assert problem in result.output


def test_a_rejected_value_is_not_printed(machine: _Machine) -> None:
    machine.write_settings('[provider]\nkind = "groq"\nheaders = "Bearer private-token"\n')

    output = machine.run(["gateway"]).output

    assert "provider.headers" in output
    assert "private-token" not in output


# ── no provider chosen yet ──────────────────────────────────────────────────


@START_COMMANDS
@pytest.mark.parametrize("at_terminal", [False, True])
def test_a_fresh_home_uses_the_key_in_the_environment(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, command: list[str], at_terminal: bool
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "placeholder")
    machine.sit_at_terminal(present=at_terminal)

    result = machine.run(command)

    assert machine.settings()["provider"]["kind"] == "groq"
    assert machine.starts == 1, result.output
    assert machine.wizard_runs == 0


def test_a_fresh_home_with_two_keys_uses_the_first_in_priority_order(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "placeholder")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")

    machine.run(["gateway"])

    assert machine.settings()["provider"]["kind"] == "anthropic"


@pytest.mark.parametrize("settings", [None, SEEDED_WITH_A_PROVIDER])
def test_a_home_with_nothing_configured_gets_the_wizard_in_a_terminal(
    machine: _Machine, settings: str | None
) -> None:
    if settings is not None:
        machine.write_settings(settings)
    machine.sit_at_terminal()

    machine.run([])

    assert machine.wizard_runs == 1


@pytest.mark.parametrize("settings", [None, SEEDED_WITH_A_PROVIDER])
def test_a_home_another_command_created_still_sets_itself_up(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, settings: str | None
) -> None:
    if settings is None:
        machine.run(["onboard"])
    else:
        machine.write_settings(settings)
    monkeypatch.setenv("GROQ_API_KEY", "placeholder")

    result = machine.run(["gateway"])

    assert machine.settings()["provider"]["kind"] == "groq"
    assert machine.starts == 1, result.output


def test_settings_without_a_provider_are_completed_and_kept(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "placeholder")
    machine.write_settings(
        "# My limits.\n[limits]\nmax_daily_cost_usd = 5.0\n\n"
        '[permissions]\ntier = "sandbox"\n\n[agent]\nname = "Ada"\n'
    )

    result = machine.run(["gateway"])

    settings = machine.settings()
    assert settings["provider"]["kind"] == "groq"
    assert settings["limits"]["max_daily_cost_usd"] == 5.0
    assert settings["permissions"]["tier"] == "sandbox"
    assert settings["agent"]["name"] == "Ada"
    assert b"# My limits." in machine.settings_bytes()
    assert PermissionGate(machine.paths.permissions_file).tier == "sandbox"
    assert machine.starts == 1, result.output


def test_a_permission_tier_from_the_environment_is_not_saved(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "placeholder")
    monkeypatch.setenv("HACHI_PERMISSION_TIER", "unrestricted")

    machine.run(["gateway"])

    assert machine.settings()["permissions"]["tier"] == "guided"
    assert PermissionGate(machine.paths.permissions_file).tier == "guided"


# ── a provider automatic setup wrote earlier ────────────────────────────────


def test_a_provider_from_automatic_setup_keeps_starting(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "placeholder")
    machine.run(["gateway"])
    before = machine.settings_bytes()
    machine.install_ollama()

    result = machine.run(["gateway"])

    assert machine.settings_bytes() == before
    assert machine.starts == 2, result.output


def test_the_default_provider_from_a_start_without_keys_gives_way_to_a_key(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = machine.run(["gateway"])
    assert "No API key found for anthropic" in first.output
    monkeypatch.setenv("GROQ_API_KEY", "placeholder")

    result = machine.run(["gateway"])

    assert machine.settings()["provider"]["kind"] == "groq"
    assert machine.starts == 1, result.output


# ── the other places that ask whether setup is needed ───────────────────────


@pytest.mark.parametrize(
    "settings", [HAND_WRITTEN, HAND_WRITTEN.replace("api_key_env", "api_key_ref"), KEYLESS_ENDPOINT]
)
def test_doctor_asks_for_nothing_when_the_settings_work(machine: _Machine, settings: str) -> None:
    """BB-1347: doctor told people with a working file to run setup."""
    machine.write_settings(settings)
    create_default_secret_store(paths=machine.paths).set("EXAMPLE_MODEL_KEY", "placeholder")

    report = json.loads(machine.run(["doctor", "--json"]).stdout)

    assert report["onboarding_needs_setup"] is False
    assert report["provider_api_key"] == "ok"
    assert "Action needed" not in machine.run(["doctor"]).output


def test_doctor_names_the_missing_key_of_a_configured_provider(machine: _Machine) -> None:
    machine.write_settings(HAND_WRITTEN)

    output = machine.run(["doctor"]).output

    assert "No API key found for openai-compatible" in output
    assert "Action needed" in output


@pytest.mark.parametrize("has_key", [False, True])
def test_the_telegram_bot_warns_only_when_the_provider_cannot_answer(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, has_key: bool
) -> None:
    machine.write_settings(HAND_WRITTEN)
    if has_key:
        monkeypatch.setenv("EXAMPLE_MODEL_KEY", "placeholder")
    adapter = MagicMock()
    adapter.poll_once.side_effect = KeyboardInterrupt
    monkeypatch.setattr("hachi.channels.telegram.TelegramAdapter", lambda *_a, **_k: adapter)
    monkeypatch.setattr("hachi.channels.runner.GatewaySessionRunner", MagicMock())

    result = machine.run(["channel", "telegram", "--token", "123:abc", "--allow", "1"])

    assert result.exit_code == 0, result.output
    assert ("no working LLM provider" in result.output) is not has_key


@pytest.mark.parametrize("has_key", [False, True])
def test_the_gateway_setup_state_follows_the_configured_provider(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, has_key: bool
) -> None:
    from hachi.cli.gateway_runtime import _InProcessGatewayRuntime

    before = machine.write_settings(HAND_WRITTEN)
    if has_key:
        monkeypatch.setenv("EXAMPLE_MODEL_KEY", "placeholder")

    state = _InProcessGatewayRuntime().setup_state()

    assert state["needs_setup"] is not has_key
    assert machine.settings_bytes() == before
    assert load_effective_config().provider.model == "sarvam-105b"


# ── an installed Ollama ─────────────────────────────────────────────────────


@pytest.fixture
def ollama(machine: _Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Install the ``ollama`` command. Its server isn't running until a test starts it."""
    machine.install_ollama()
    _serve_models(monkeypatch, None)


def _serve_models(monkeypatch: pytest.MonkeyPatch, models: list[str] | None) -> None:
    """Answer as an Ollama server that has *models*, or refuse the connection for None."""

    def answer(_self: object, request: httpx.Request) -> httpx.Response:
        if models is None:
            raise httpx.ConnectError("Connection refused", request=request)
        return httpx.Response(200, json={"models": [{"name": name} for name in models]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", answer)


@pytest.mark.usefixtures("ollama")
@pytest.mark.parametrize("models", [None, [], ["nomic-embed-text:latest"]])
def test_an_ollama_that_cannot_answer_does_not_skip_the_setup(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, models: list[str] | None
) -> None:
    """BB-443: the first start chose an Ollama that wasn't running, and every message failed."""
    _serve_models(monkeypatch, models)
    machine.sit_at_terminal()

    machine.run([])

    assert machine.wizard_runs == 1


@pytest.mark.usefixtures("ollama")
@START_COMMANDS
def test_a_start_without_a_terminal_does_not_choose_a_stopped_ollama(
    machine: _Machine, command: list[str]
) -> None:
    """BB-443: ``hachi serve`` started with a provider that refused every message."""
    result = machine.run(command)

    assert "ollama" not in machine.settings()["provider"]["kind"]
    assert machine.starts == 0
    assert "hachi quickstart" in result.output


@pytest.mark.usefixtures("ollama")
@pytest.mark.parametrize(
    ("models", "chosen"),
    [
        (["qwen3:8b", "llama3.1:latest"], "llama3.1:latest"),
        (["nomic-embed-text:latest", "qwen3:8b"], "qwen3:8b"),
    ],
)
def test_a_running_ollama_is_chosen_with_a_model_it_has(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch, models: list[str], chosen: str
) -> None:
    """BB-443: the start chose ``llama3.1`` whether or not Ollama had it."""
    _serve_models(monkeypatch, models)
    machine.sit_at_terminal()

    result = machine.run([])

    provider = machine.settings()["provider"]
    assert (provider["kind"], provider["model"]) == ("ollama", chosen)
    assert (machine.wizard_runs, machine.starts) == (0, 1), result.output


@pytest.mark.usefixtures("ollama")
def test_setup_command_does_not_choose_a_stopped_ollama(
    machine: _Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-443: ``hachi setup`` preferred an installed Ollama to the key the user had set."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "placeholder")

    machine.run(["setup"])

    assert machine.settings()["provider"]["kind"] == "anthropic"
