from __future__ import annotations

from pathlib import Path

import pytest

from hachi.core.config import preview_project_env, trust_project_env
from hachi.core.llm import AnthropicClient, create_llm_client


@pytest.mark.usefixtures("isolated_hachi_home")
def test_create_llm_client_reads_api_key_from_dotenv(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)

    (tmp_path / ".env").write_text(
        "ANTHROPIC_API_KEY=test-dotenv-key\n",
        encoding="utf-8",
    )
    trust_project_env(preview_project_env(tmp_path))

    client = create_llm_client(
        {
            "kind": "anthropic",
            "model": "claude-haiku-4-5",
            "api_key_env": "ANTHROPIC_API_KEY",
        }
    )

    assert isinstance(client, AnthropicClient)
    assert client.api_key == "test-dotenv-key"


class _SavedKeys:
    """A secret store that holds what setup saved in the OS keyring."""

    def __init__(self, **keys: str) -> None:
        self._keys = keys

    def get(self, key: str) -> str | None:
        return self._keys.get(key)


@pytest.mark.parametrize("api_key_env", ["ANTHROPIC_API_KEY", None])
def test_a_key_that_setup_saved_is_found_in_a_new_process(
    monkeypatch, tmp_path: Path, api_key_env: str | None
) -> None:
    """BB-331: setup records only the variable name, and the key is in the keyring."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)

    client = create_llm_client(
        {"kind": "anthropic", "model": "claude-haiku-4-5", "api_key_env": api_key_env},
        secret_store=_SavedKeys(ANTHROPIC_API_KEY="saved-key"),
    )

    assert isinstance(client, AnthropicClient)
    assert client.api_key == "saved-key"


def test_an_exported_key_wins_over_a_saved_one(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "exported-key")
    monkeypatch.chdir(tmp_path)

    client = create_llm_client(
        {
            "kind": "openai-compatible",
            "model": "m",
            "base_url": "http://127.0.0.1:1/v1",
            "api_key_env": "OPENAI_API_KEY",
        },
        secret_store=_SavedKeys(OPENAI_API_KEY="saved-key"),
    )

    assert client.api_key == "exported-key"


@pytest.mark.parametrize(
    "provider",
    [
        {"kind": "openai-compatible", "base_url": "http://127.0.0.1:1/v1"},
        {"kind": "openai-compatible", "api_key_env": "ANTHROPIC_API_KEY"},
        {"kind": "ollama"},
        {"kind": "groq", "base_url": "http://127.0.0.1:1/v1", "api_key_env": "GROQ_API_KEY"},
    ],
)
def test_a_saved_key_goes_only_to_its_own_provider(
    monkeypatch, tmp_path: Path, provider: dict[str, str]
) -> None:
    """BB-334: older settings can still name the key of the provider used before."""
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    keys = _SavedKeys(ANTHROPIC_API_KEY="a", OPENAI_API_KEY="o", GROQ_API_KEY="g")

    client = create_llm_client(
        {"model": "m", "api_key_env": "OPENAI_API_KEY", **provider}, secret_store=keys
    )

    assert not client.api_key


def test_a_saved_key_named_for_a_custom_endpoint_is_used(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)

    client = create_llm_client(
        {
            "kind": "openai-compatible",
            "model": "m",
            "base_url": "http://127.0.0.1:1/v1",
            "api_key_env": "OPENAI_API_KEY",
            "api_key_ref": "OPENAI_API_KEY",
        },
        secret_store=_SavedKeys(OPENAI_API_KEY="endpoint-key"),
    )

    assert client.api_key == "endpoint-key"


def test_the_saved_anthropic_key_wins_over_an_old_reference(monkeypatch, tmp_path: Path) -> None:
    """BB-331: a reference left from another provider must not replace the right key."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)

    client = create_llm_client(
        {"kind": "anthropic", "model": "m", "api_key_ref": "OPENAI_API_KEY"},
        secret_store=_SavedKeys(ANTHROPIC_API_KEY="right", OPENAI_API_KEY="wrong"),
    )

    assert client.api_key == "right"


@pytest.mark.parametrize(
    ("kind", "env_var"),
    [
        ("openrouter", "OPENROUTER_API_KEY"),
        ("groq", "GROQ_API_KEY"),
        ("together", "TOGETHER_API_KEY"),
        ("deepseek", "DEEPSEEK_API_KEY"),
    ],
)
def test_builtin_kind_falls_back_to_default_api_key_env(
    monkeypatch, tmp_path: Path, kind: str, env_var: str
) -> None:
    """When api_key_env and api_key_ref are unset, built-in kinds read their default env var."""
    monkeypatch.setenv(env_var, f"key-for-{kind}")
    monkeypatch.chdir(tmp_path)

    client = create_llm_client({"kind": kind, "model": "test-model"})

    assert client.api_key == f"key-for-{kind}"


def test_builtin_kind_uses_saved_key_when_env_unset(monkeypatch, tmp_path: Path) -> None:
    """When env, api_key_env, and api_key_ref are unset, openrouter reads its saved key."""
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)

    client = create_llm_client(
        {"kind": "openrouter", "model": "meta-llama/llama-3.3-70b-instruct"},
        secret_store=_SavedKeys(OPENROUTER_API_KEY="saved-openrouter-key"),
    )

    assert client.api_key == "saved-openrouter-key"


def test_custom_base_url_does_not_fall_back_to_default_env_key(monkeypatch, tmp_path: Path) -> None:
    """BB-334: do not send a built-in provider env key to an unrelated custom base_url."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "should-not-leak")
    monkeypatch.chdir(tmp_path)

    client = create_llm_client(
        {
            "kind": "openrouter",
            "model": "m",
            "base_url": "http://127.0.0.1:9999/v1",
        }
    )

    assert not client.api_key


def test_explicit_api_key_ref_does_not_fall_back_to_default_env_key(
    monkeypatch, tmp_path: Path
) -> None:
    """When api_key_ref is explicitly set, do not silently fall back to OPENROUTER_API_KEY."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "env-openrouter-key")
    monkeypatch.chdir(tmp_path)

    client = create_llm_client(
        {
            "kind": "openrouter",
            "model": "m",
            "api_key_ref": "MISSING_REF",
        },
        secret_store=_SavedKeys(),
    )

    assert not client.api_key


@pytest.mark.parametrize("kind", ["openai-compatible", "openai"])
def test_custom_openai_base_url_env_does_not_leak_exported_or_saved_key(
    monkeypatch, tmp_path: Path, kind: str
) -> None:
    """BB-334: OPENAI_BASE_URL pointing to another server must not receive OPENAI_API_KEY."""
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9999/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "should-not-leak")
    monkeypatch.chdir(tmp_path)

    exported = create_llm_client({"kind": kind, "model": "m"})
    assert not exported.api_key

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    saved = create_llm_client(
        {"kind": kind, "model": "m"},
        secret_store=_SavedKeys(OPENAI_API_KEY="saved-should-not-leak"),
    )
    assert not saved.api_key


def test_openai_kind_and_trailing_slash_own_url_use_default_env_key(
    monkeypatch, tmp_path: Path
) -> None:
    """kind='openai' and own base_url with trailing slash still read their default env var."""
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "key-for-openai")
    monkeypatch.setenv("OPENROUTER_API_KEY", "key-for-openrouter")
    monkeypatch.chdir(tmp_path)

    openai_client = create_llm_client({"kind": "openai", "model": "gpt-4o-mini"})
    assert openai_client.api_key == "key-for-openai"

    or_client = create_llm_client(
        {
            "kind": "openrouter",
            "model": "openai/gpt-4o-mini",
            "base_url": "https://openrouter.ai/api/v1/",
        }
    )
    assert or_client.api_key == "key-for-openrouter"
