"""The full-screen chat says that Hachi left out the .env file of the start folder (BB-1075).

The line on stderr can't be read there, because the chat takes the whole screen at once.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.app import App

from hachi.cli.launch import _launch_cockpit
from hachi.core.config import preview_project_env, trust_project_env
from tests.integration.model_server import ModelServer, configure


@pytest.fixture
def project(
    decoy: ModelServer, chosen: ModelServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """The start folder, whose .env file sets a stricter tier."""
    configure(chosen, "openai-compatible", "own-model")
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / ".env").write_text("HACHI_PERMISSION_TIER=sandbox\n", encoding="utf-8")
    monkeypatch.chdir(folder)
    monkeypatch.delenv("HACHI_DISABLE_DOTENV_AUTOLOAD", raising=False)
    return folder


def _open_chat(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Open the chat as ``hachi`` does, and return what it says before anybody types."""
    said: list[str] = []

    async def _look(app: App[None]) -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            said.extend(notification.message for notification in app._notifications)

    monkeypatch.setattr(App, "run", lambda app: asyncio.run(_look(app)))
    _launch_cockpit()
    return said


def test_the_chat_names_the_command(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    [notice] = _open_chat(monkeypatch)

    assert "didn't load the .env file" in notice
    assert "hachi trust add" in notice


def test_the_chat_says_nothing_about_a_trusted_file(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trust_project_env(preview_project_env())

    assert _open_chat(monkeypatch) == []


def test_the_chat_says_nothing_when_the_load_is_off(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HACHI_DISABLE_DOTENV_AUTOLOAD", "1")

    assert _open_chat(monkeypatch) == []
