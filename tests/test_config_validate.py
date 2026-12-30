"""Tests for config validation: the pure rule checks + the CLI command."""

from __future__ import annotations

import json
from types import SimpleNamespace

from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import check_max_active_tokens_env, validate_config

runner = CliRunner()


def _cfg(
    *,
    kind: str = "anthropic",
    model: str = "claude-haiku-4-5",
    allowed: list[str] | None = None,
    tier: str = "guided",
    max_tokens: int = 8192,
) -> SimpleNamespace:
    return SimpleNamespace(
        provider=SimpleNamespace(
            kind=kind, model=model, allowed_models=allowed or [], api_key_env="ANTHROPIC_API_KEY"
        ),
        permissions=SimpleNamespace(tier=tier),
        agent=SimpleNamespace(max_tokens=max_tokens),
    )


# --- pure validator ------------------------------------------------------
def test_validate_config_all_good() -> None:
    report = validate_config(_cfg(), provider_key_ok=True, provider_key_detail="ok")
    assert report["ok"] is True
    names = {c["name"] for c in report["checks"]}
    assert {"provider_kind", "permission_tier", "max_tokens", "provider_api_key"} <= names


def test_validate_config_unknown_kind_and_tier_fail() -> None:
    report = validate_config(_cfg(kind="bogus", tier="god-mode"))
    by_name = {c["name"]: c["ok"] for c in report["checks"]}
    assert by_name["provider_kind"] is False
    assert by_name["permission_tier"] is False
    assert report["ok"] is False


def test_validate_config_model_allowlist_consistency() -> None:
    # configured model NOT in the allowlist → would be blocked → fail
    bad = validate_config(_cfg(model="gpt-4.1", allowed=["claude-haiku-4-5"]))
    by_name = {c["name"]: c["ok"] for c in bad["checks"]}
    assert by_name["model_allowlist"] is False
    assert bad["ok"] is False

    # configured model in the allowlist → pass
    good = validate_config(_cfg(model="claude-haiku-4-5", allowed=["claude-haiku-4-5"]))
    by_name = {c["name"]: c["ok"] for c in good["checks"]}
    assert by_name["model_allowlist"] is True


def test_validate_config_no_allowlist_skips_that_check() -> None:
    report = validate_config(_cfg(allowed=[]))
    names = {c["name"] for c in report["checks"]}
    assert "model_allowlist" not in names


def test_validate_config_bad_max_tokens() -> None:
    report = validate_config(_cfg(max_tokens=0))
    by_name = {c["name"]: c["ok"] for c in report["checks"]}
    assert by_name["max_tokens"] is False


def test_validate_config_key_failure_marks_overall_bad() -> None:
    report = validate_config(_cfg(), provider_key_ok=False, provider_key_detail="No API key")
    by_name = {c["name"]: c["ok"] for c in report["checks"]}
    assert by_name["provider_api_key"] is False
    assert report["ok"] is False


# --- CLI command ---------------------------------------------------------
def test_cli_config_validate_ok(monkeypatch) -> None:
    monkeypatch.setattr("hachi.cli.commands.config.load_effective_config", lambda: _cfg())
    monkeypatch.setattr(
        "hachi.core.config._onboarding.OnboardingService.validate_provider",
        lambda self, **kw: (True, "key resolved"),
    )
    result = runner.invoke(app, ["config-validate", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is True


def test_cli_config_validate_nonzero_on_problem(monkeypatch) -> None:
    monkeypatch.setattr(
        "hachi.cli.commands.config.load_effective_config",
        lambda: _cfg(model="gpt-4.1", allowed=["claude-haiku-4-5"]),
    )
    monkeypatch.setattr(
        "hachi.core.config._onboarding.OnboardingService.validate_provider",
        lambda self, **kw: (True, "key resolved"),
    )
    result = runner.invoke(app, ["config-validate", "--json"])
    assert result.exit_code == 1  # CI gate: bad config → non-zero
    payload = json.loads(result.stdout)
    assert payload["ok"] is False


def test_cli_config_validate_human_readable(monkeypatch) -> None:
    monkeypatch.setattr("hachi.cli.commands.config.load_effective_config", lambda: _cfg())
    monkeypatch.setattr(
        "hachi.core.config._onboarding.OnboardingService.validate_provider",
        lambda self, **kw: (True, "key resolved"),
    )
    result = runner.invoke(app, ["config-validate"])
    assert result.exit_code == 0, result.output
    assert "Config validation" in result.output
    assert "provider_kind" in result.output


def _patch_doctor_env(monkeypatch, tmp_path) -> None:
    from hachi.core.config import LimitsSettings, MemorySettings

    config_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    state_dir = tmp_path / "state"
    for directory in (config_dir, data_dir, state_dir):
        directory.mkdir(exist_ok=True)
    settings_toml = config_dir / "settings.toml"
    settings_toml.write_text("[provider]\nkind='anthropic'\n", encoding="utf-8")

    fake_paths = SimpleNamespace(
        config_dir=config_dir,
        data_dir=data_dir,
        state_dir=state_dir,
        global_config_toml=settings_toml,
        skills_dir=data_dir / "skills",
    )
    fake_config = SimpleNamespace(
        provider=SimpleNamespace(kind="anthropic", model="claude-haiku-4-5", api_key_env=None),
        permissions=SimpleNamespace(tier="guided"),
        memory=MemorySettings(),
        limits=LimitsSettings(),
    )

    class FakeOnboardingService:
        def __init__(self, paths) -> None:
            self.paths = paths

        def needs_setup(self) -> bool:
            return False

        def validate_provider(self, *, kind, api_key_env=None):
            return (True, "ok")

        def detect_environment(self) -> dict[str, bool]:
            return {"anthropic_env": True}

    class FakeSecretStore:
        def healthcheck(self) -> dict[str, str]:
            return {"backend": "memory", "status": "ok"}

    monkeypatch.setattr("hachi.cli.commands.diagnostics.get_hachi_paths", lambda: fake_paths)
    monkeypatch.setattr("hachi.cli.commands.diagnostics.load_effective_config", lambda: fake_config)
    monkeypatch.setattr("hachi.cli.commands.diagnostics.OnboardingService", FakeOnboardingService)
    monkeypatch.setattr(
        "hachi.cli.commands.diagnostics.create_default_secret_store",
        lambda paths=None: FakeSecretStore(),
    )


def test_validate_config_max_active_tokens_env() -> None:
    for bad in (
        "24k",
        "0",
        "-5",
        "12.5",
        "   ",
        "24_000",
        "+24000",
        "\u0662\u0664\u0660\u0660\u0660",
    ):
        report = validate_config(_cfg(), max_active_tokens_env=bad)
        assert report["ok"] is False
        check = next(c for c in report["checks"] if c["name"] == "max_active_tokens_env")
        assert check["ok"] is False
        assert "HACHI_MAX_ACTIVE_TOKENS" in check["detail"]
        assert "positive whole number" in check["detail"]

    for good in (None, "", "24000", " 24000 "):
        report = validate_config(_cfg(), max_active_tokens_env=good)
        assert report["ok"] is True
        assert all(c["name"] != "max_active_tokens_env" for c in report["checks"])


def test_the_budget_check_agrees_with_the_runtime_parser() -> None:
    """The config check cannot import memory, so keep its rule tied to the runtime one."""
    from hachi.core.errors import ConfigError
    from hachi.core.memory import parse_active_token_budget

    values = ("24k", "0", "-5", "12.5", "   ", "24000", "24_000", "+24000", " 24000 ", "٢٤٠٠٠")
    for value in values:
        try:
            parse_active_token_budget(value)
            runtime_ok = True
        except ConfigError:
            runtime_ok = False
        assert (check_max_active_tokens_env(value) is None) is runtime_ok, value


def test_cli_config_validate_reports_invalid_max_active_tokens(monkeypatch) -> None:
    monkeypatch.setattr("hachi.cli.commands.config.load_effective_config", lambda: _cfg())
    monkeypatch.setattr(
        "hachi.core.config._onboarding.OnboardingService.validate_provider",
        lambda self, **kw: (True, "key resolved"),
    )

    monkeypatch.setenv("HACHI_MAX_ACTIVE_TOKENS", "24k")
    bad_json = runner.invoke(app, ["config-validate", "--json"])
    assert bad_json.exit_code == 1, bad_json.output
    payload = json.loads(bad_json.stdout)
    assert payload["ok"] is False
    issue = next(c for c in payload["checks"] if c["name"] == "max_active_tokens_env")
    assert issue["ok"] is False
    assert "HACHI_MAX_ACTIVE_TOKENS" in issue["detail"]

    bad_text = runner.invoke(app, ["config-validate"])
    assert bad_text.exit_code == 1, bad_text.output
    assert "max_active_tokens_env" in bad_text.output
    assert "positive whole number" in bad_text.output

    monkeypatch.setenv("HACHI_MAX_ACTIVE_TOKENS", "24000")
    ok_json = runner.invoke(app, ["config-validate", "--json"])
    assert ok_json.exit_code == 0, ok_json.output
    ok_payload = json.loads(ok_json.stdout)
    assert ok_payload["ok"] is True
    assert all(c["name"] != "max_active_tokens_env" for c in ok_payload["checks"])

    monkeypatch.delenv("HACHI_MAX_ACTIVE_TOKENS", raising=False)
    unset_json = runner.invoke(app, ["config-validate", "--json"])
    assert unset_json.exit_code == 0, unset_json.output
    unset_checks = json.loads(unset_json.stdout)["checks"]
    assert all(c["name"] != "max_active_tokens_env" for c in unset_checks)


def test_cli_doctor_reports_invalid_max_active_tokens(monkeypatch, tmp_path) -> None:
    _patch_doctor_env(monkeypatch, tmp_path)

    monkeypatch.setenv("HACHI_MAX_ACTIVE_TOKENS", "24k")
    bad_json = runner.invoke(app, ["doctor", "--json"])
    assert bad_json.exit_code == 0, bad_json.output
    payload = json.loads(bad_json.stdout)
    issue = payload["max_active_tokens_env"]
    assert issue["ok"] is False
    assert "HACHI_MAX_ACTIVE_TOKENS" in issue["detail"]
    assert "positive whole number" in issue["detail"]

    bad_text = runner.invoke(app, ["doctor"])
    assert bad_text.exit_code == 0, bad_text.output
    assert "HACHI_MAX_ACTIVE_TOKENS" in bad_text.output
    assert "positive whole number" in bad_text.output

    monkeypatch.setenv("HACHI_MAX_ACTIVE_TOKENS", "24000")
    ok_json = runner.invoke(app, ["doctor", "--json"])
    assert ok_json.exit_code == 0, ok_json.output
    assert "max_active_tokens_env" not in json.loads(ok_json.stdout)

    monkeypatch.delenv("HACHI_MAX_ACTIVE_TOKENS", raising=False)
    unset_json = runner.invoke(app, ["doctor", "--json"])
    assert unset_json.exit_code == 0, unset_json.output
    assert "max_active_tokens_env" not in json.loads(unset_json.stdout)
