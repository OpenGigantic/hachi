"""Regression tests for ``--continue`` and ``--resume`` with ``--repl``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.sessions import SessionStore

runner = CliRunner()


def _make_fake_agent() -> SimpleNamespace:
    return SimpleNamespace(
        skill_engine=SimpleNamespace(node_count=1),
        permission_gate=SimpleNamespace(summary="guided"),
        chat=lambda _text: "ok",
        shutdown=lambda: None,
    )


def _stub_launch_io(
    monkeypatch: pytest.MonkeyPatch,
    *,
    prompt_replies: list[str],
) -> list[str | None]:
    """Stub terminal setup, prompts, and boot_agent; return captured resume ids."""
    captured: list[str | None] = []
    replies = iter(prompt_replies)

    def _fake_boot_agent(
        *,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        resume_session_id: str | None = None,
        **_kwargs: Any,
    ) -> SimpleNamespace:
        del on_event
        captured.append(resume_session_id)
        return _make_fake_agent()

    def _fake_prompt_ask(*_args: Any, **_kwargs: Any) -> str:
        return next(replies)

    monkeypatch.setattr("hachi.cli.launch.ensure_workspace", lambda: None)
    monkeypatch.setattr("hachi.cli.launch._run_first_launch_setup", lambda: None)
    monkeypatch.setattr("hachi.cli.launch._apply_quick_setup_if_needed", lambda: None)
    monkeypatch.setattr("hachi.cli.launch._pre_flight_check", lambda: True)
    monkeypatch.setattr("hachi.cli.launch.ensure_device_permissions", lambda _c: None)
    monkeypatch.setattr("hachi.cli.launch.boot_agent", _fake_boot_agent)
    monkeypatch.setattr("hachi.cli.launch.Prompt.ask", _fake_prompt_ask)
    return captured


def _seed_sessions() -> tuple[str, str]:
    """Create two persisted sessions and return ``(older_id, newer_id)``."""
    store = SessionStore()
    try:
        older_id = store.start_session(model="test-model")
        store.log_message(older_id, "user", "First conversation.")
        store.log_message(older_id, "assistant", "Noted.")

        newer_id = store.start_session(model="test-model")
        store.log_message(newer_id, "user", "My dog is called Biscuit.")
        store.log_message(newer_id, "assistant", "Got it.")
        return older_id, newer_id
    finally:
        store.shutdown()


def test_repl_continue_passes_latest_session_id_to_boot_agent(
    isolated_hachi_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del isolated_hachi_home
    _older_id, newer_id = _seed_sessions()
    captured = _stub_launch_io(monkeypatch, prompt_replies=["exit"])

    result = runner.invoke(app, ["run", "--repl", "--continue"])

    assert result.exit_code == 0, result.output
    assert captured == [newer_id]


def test_repl_resume_passes_selected_session_id_to_boot_agent(
    isolated_hachi_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del isolated_hachi_home
    older_id, _newer_id = _seed_sessions()
    captured = _stub_launch_io(monkeypatch, prompt_replies=["2", "exit"])

    result = runner.invoke(app, ["run", "--repl", "--resume"])

    assert result.exit_code == 0, result.output
    assert captured == [older_id]


def test_root_repl_continue_passes_latest_session_id_to_boot_agent(
    isolated_hachi_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del isolated_hachi_home
    _older_id, newer_id = _seed_sessions()
    captured = _stub_launch_io(monkeypatch, prompt_replies=["exit"])

    result = runner.invoke(app, ["--repl", "--continue"])

    assert result.exit_code == 0, result.output
    assert captured == [newer_id]


def test_repl_continue_without_prior_sessions_starts_fresh(
    isolated_hachi_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del isolated_hachi_home
    captured = _stub_launch_io(monkeypatch, prompt_replies=["exit"])

    result = runner.invoke(app, ["run", "--repl", "--continue"])

    assert result.exit_code == 0, result.output
    assert captured == [None]
    assert "No previous session to continue. Starting fresh." in result.output


def test_repl_resume_empty_selection_starts_fresh(
    isolated_hachi_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del isolated_hachi_home
    _seed_sessions()
    captured = _stub_launch_io(monkeypatch, prompt_replies=["", "exit"])

    result = runner.invoke(app, ["run", "--repl", "--resume"])

    assert result.exit_code == 0, result.output
    assert "Resume a session" in result.output
    assert captured == [None]


def test_repl_without_resume_flags_passes_none(
    isolated_hachi_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del isolated_hachi_home
    _seed_sessions()
    captured = _stub_launch_io(monkeypatch, prompt_replies=["exit"])

    result = runner.invoke(app, ["run", "--repl"])

    assert result.exit_code == 0, result.output
    assert captured == [None]
