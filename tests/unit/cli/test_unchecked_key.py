"""What the setup does with a key that it couldn't check."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from rich.console import Console

from hachi.cli.wizard import run_guided_setup
from hachi.core.config import (
    OnboardingService,
    ProviderProbeResult,
    get_hachi_paths,
    load_effective_config,
)

KEY = "typed-while-offline"


@pytest.mark.parametrize("status_code", [None, 429, 503], ids=["offline", "no-credit", "down"])
def test_a_key_that_could_not_be_checked_is_kept(
    isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch, status_code: int | None
) -> None:
    """BB-444: "Continue without checking" dropped the key, and the start asked for it again."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("HACHI_SECRET_STORE", "dotenv")
    # The key, "Continue without checking", the default folders, and no spending limit.
    answers = iter([KEY, "3", "", ""])
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *_args, **_options: next(answers))
    shown = io.StringIO()

    result = run_guided_setup(
        console=Console(file=shown, width=120),
        provider="anthropic",
        tier="guided",
        probe_fn=lambda **_options: ProviderProbeResult(
            ok=False, status_code=status_code, message="Could not reach the server."
        ),
        interactive_arrows=False,
    )

    assert (result.key_storage, result.verified) == ("dotenv", False)
    assert "Not checked" in shown.getvalue()
    assert KEY in (get_hachi_paths().config_dir / ".env").read_text(encoding="utf-8")
    assert load_effective_config().provider.api_key_env == "ANTHROPIC_API_KEY"
    assert not OnboardingService().needs_provider_key()
    assert KEY not in shown.getvalue()
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
