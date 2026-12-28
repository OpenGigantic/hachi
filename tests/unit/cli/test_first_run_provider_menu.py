"""Tests for the provider menu that the first-run recovery prompt shows."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hachi.cli.first_run import _pre_flight_check
from hachi.cli.wizard import PROVIDER_CATALOG
from hachi.core.config import (
    default_api_key_env_for,
    default_model_for,
    get_hachi_paths,
    load_effective_config,
    permissions_in_force,
    save_permission_tier,
    write_global_config,
)

_KEY_ENV_NAMES = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_AI_API_KEY",
    "OPENROUTER_API_KEY",
    "GROQ_API_KEY",
    "DEEPSEEK_API_KEY",
    "TOGETHER_API_KEY",
)

_LABELS = {spec.kind: spec.label for spec in PROVIDER_CATALOG}

# The kinds the menu switches to with a typed key, in the order the catalog lists them.
_KEYED_ALTERNATIVES = tuple(
    spec.kind for spec in PROVIDER_CATALOG if spec.kind not in {"anthropic", "ollama", "custom"}
)


class _Terminal:
    """A stand-in for ``sys.stdin`` that reports a terminal."""

    def isatty(self) -> bool:
        return True


class _ScriptedPrompt:
    """Answers the menu by label and the key prompt with a fixed value.

    It reads the menu from the captured output, so a test names the entry it wants
    and doesn't depend on where the menu puts it.
    """

    def __init__(self, capsys: pytest.CaptureFixture[str], *, label: str, key: str) -> None:
        self._capsys = capsys
        self._label = label
        self._key = key
        self.menu = ""
        self.prompts: list[str] = []

    def ask(self, prompt: str, *, choices: list[str] | None = None, **_: object) -> str:
        self.prompts.append(prompt)
        if choices is None:
            return self._key
        self.menu += self._capsys.readouterr().out
        match = re.search(rf"(\d+) +{re.escape(self._label)}", self.menu)
        assert match, f"No menu entry starts with {self._label!r}:\n{self.menu}"
        return match.group(1)


@pytest.fixture(autouse=True)
def _first_run(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Start from a fresh install in a terminal with no provider key set."""
    for name in _KEY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HACHI_SECRET_STORE", "dotenv")
    monkeypatch.setattr("sys.stdin", _Terminal())
    monkeypatch.setattr("hachi.core.config._onboarding.shutil.which", lambda _name: None)


def _run_menu(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    label: str,
    key: str = "test-key",
) -> tuple[bool, _ScriptedPrompt]:
    prompt = _ScriptedPrompt(capsys, label=label, key=key)
    monkeypatch.setattr("hachi.cli.first_run.Prompt.ask", prompt.ask)
    return _pre_flight_check(), prompt


@pytest.mark.parametrize("kind", _KEYED_ALTERNATIVES)
def test_menu_switches_to_each_quickstart_provider(
    kind: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Issue #782: the menu offered only Gemini, so OpenRouter users edited settings.toml."""
    ready, _ = _run_menu(monkeypatch, capsys, label=f"Switch to: {_LABELS[kind]}")

    provider = load_effective_config().provider
    assert ready is True
    assert provider.kind == kind
    assert provider.model == default_model_for(kind)
    assert provider.api_key_env == default_api_key_env_for(kind)


def test_menu_names_the_key_it_asks_for(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, prompt = _run_menu(monkeypatch, capsys, label="Switch to: OpenRouter")

    assert "Paste your OPENROUTER_API_KEY" in prompt.prompts


def test_menu_points_to_quickstart_for_other_setups(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Issue #782: the menu didn't mention `hachi quickstart`."""
    ready, prompt = _run_menu(monkeypatch, capsys, label="Skip")

    _, menu = prompt.menu.split("Choose an option:")
    assert ready is False
    assert "hachi quickstart" in menu


def test_menu_leaves_the_config_alone_when_you_skip(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _run_menu(monkeypatch, capsys, label="Skip")

    assert load_effective_config().provider.kind == "anthropic"


def test_menu_does_not_offer_the_provider_that_is_already_configured(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, prompt = _run_menu(monkeypatch, capsys, label="Skip")

    assert "Enter my anthropic API key now" in prompt.menu
    assert "Switch to: Anthropic" not in prompt.menu


@pytest.mark.parametrize("kind", ["gemini", "openrouter"])
def test_switch_uses_the_provider_you_picked_not_another_key_in_the_environment(
    kind: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """BB-344: the switch re-derived the provider from the environment and picked Groq."""
    monkeypatch.setenv("GROQ_API_KEY", "groq-key-from-another-tool")

    ready, _ = _run_menu(monkeypatch, capsys, label=f"Switch to: {_LABELS[kind]}")

    assert ready is True
    assert load_effective_config().provider.kind == kind


def test_switch_to_ollama_uses_the_local_endpoint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """BB-344: a key for another provider in the environment overrode the Ollama pick."""
    monkeypatch.setattr(
        "hachi.core.config._onboarding.shutil.which", lambda _name: "/usr/bin/ollama"
    )
    monkeypatch.setenv("GROQ_API_KEY", "groq-key-from-another-tool")

    ready, _ = _run_menu(monkeypatch, capsys, label="Switch to: Ollama")

    provider = load_effective_config().provider
    assert ready is True
    assert provider.kind == "ollama"
    assert provider.base_url == "http://127.0.0.1:11434/v1"
    assert provider.model == default_model_for("ollama")


def test_switch_with_an_empty_key_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ready, _ = _run_menu(monkeypatch, capsys, label="Switch to: OpenRouter", key="   ")

    assert ready is False
    assert load_effective_config().provider.kind == "anthropic"


def test_a_typed_key_never_lands_in_settings_toml(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _run_menu(monkeypatch, capsys, label="Switch to: OpenRouter", key="sk-or-secret")

    settings = get_hachi_paths().global_config_toml
    assert settings.exists()
    assert "sk-or-secret" not in settings.read_text()


def _start_from_a_custom_endpoint() -> None:
    """Save a config that points at a proxy with its own headers and key reference."""
    config = load_effective_config()
    config.provider.kind = "openai-compatible"
    config.provider.model = "proxy-model"
    config.provider.base_url = "https://old-proxy.example/v1"
    config.provider.headers = {"X-Old": "1"}
    config.provider.api_key_env = "OLD_PROXY_KEY"
    config.provider.api_key_ref = "OLD_PROXY_KEY"
    write_global_config(config)


@pytest.mark.parametrize("kind", ["gemini", "openrouter"])
def test_switch_drops_the_old_endpoint_headers_and_key_reference(
    kind: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review of #782: the old proxy's URL and headers stayed on the new provider."""
    _start_from_a_custom_endpoint()

    ready, _ = _run_menu(monkeypatch, capsys, label=f"Switch to: {_LABELS[kind]}")

    provider = load_effective_config().provider
    assert ready is True
    assert provider.kind == kind
    assert provider.base_url is None
    assert provider.headers == {}
    assert provider.api_key_ref is None
    assert provider.api_key_env == default_api_key_env_for(kind)


def test_switch_to_ollama_drops_the_old_headers_and_key_reference(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "hachi.core.config._onboarding.shutil.which", lambda _name: "/usr/bin/ollama"
    )
    _start_from_a_custom_endpoint()

    _run_menu(monkeypatch, capsys, label="Switch to: Ollama")

    provider = load_effective_config().provider
    assert provider.base_url == "http://127.0.0.1:11434/v1"
    assert provider.headers == {}
    assert provider.api_key_ref is None


def test_entering_a_key_for_the_current_provider_keeps_its_endpoint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Option 1 is not a switch, so the custom endpoint and headers stay."""
    _start_from_a_custom_endpoint()

    ready, _ = _run_menu(monkeypatch, capsys, label="Enter my openai-compatible API key now")

    provider = load_effective_config().provider
    assert ready is True
    assert provider.base_url == "https://old-proxy.example/v1"
    assert provider.headers == {"X-Old": "1"}


@pytest.mark.parametrize("tier", ["sandbox", "guided", "unrestricted"])
def test_switching_the_provider_keeps_the_permission_tier(
    tier: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """BB-1432: someone in the sandbox who switched providers was moved to guided."""
    save_permission_tier(tier)

    ready, _ = _run_menu(monkeypatch, capsys, label=f"Switch to: {_LABELS['groq']}")

    assert ready
    assert permissions_in_force().gate.tier == tier
    assert load_effective_config().permissions.tier == tier


def test_switching_the_provider_on_a_fresh_install_writes_the_guided_tier(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    permissions_file = get_hachi_paths().permissions_file
    assert not permissions_file.exists()

    ready, _ = _run_menu(monkeypatch, capsys, label=f"Switch to: {_LABELS['groq']}")

    assert ready
    assert permissions_file.exists()
    assert permissions_in_force().gate.tier == "guided"
