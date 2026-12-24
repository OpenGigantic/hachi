"""Data that version 0.4.0 wrote works in this version, and 0.4.0 can still use it afterward.

``tests/fixtures/data_of_0_4_0`` holds what 0.4.0 left after a chat of three turns on ``gpt-4o``,
``hachi memory add``, ``hachi schedule add``, and an exit before its background jobs ran.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from hachi.core.memory import MemoryIndex
from hachi.core.sessions import SessionStore
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import SECRET, ModelServer

_SAMPLE = Path(__file__).parents[1] / "fixtures" / "data_of_0_4_0"
_CHAT = "d1a1207ef08b4029"


@pytest.fixture(autouse=True)
def old_settings(decoy: ModelServer, chosen: ModelServer) -> str:
    """Put the data of 0.4.0 in this test's folders, and return its settings file's text."""
    paths = get_hachi_paths()
    for folder in (paths.state_dir, paths.memory_dir, paths.config_dir):
        folder.mkdir(parents=True, exist_ok=True)
    for name in ("sessions", "jobs"):
        with closing(sqlite3.connect(paths.state_dir / f"{name}.db")) as conn:
            conn.executescript((_SAMPLE / f"{name}.sql").read_text(encoding="utf-8"))
    for name, folder in (("schedules.json", paths.state_dir), ("core_memory.og", paths.memory_dir)):
        (folder / name).write_bytes((_SAMPLE / name).read_bytes())
    settings = (_SAMPLE / "settings.toml").read_text(encoding="utf-8")
    settings = settings.replace("http://127.0.0.1:18971", chosen.url)
    paths.global_config_toml.write_text(settings, encoding="utf-8")
    return settings


def _hachi(*args: str) -> str:
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.stdout


def test_a_chat_goes_on_with_its_history(
    chosen: ModelServer, boot: Callable[..., AgentSession]
) -> None:
    assert "The harbor plan starts on Monday." in _hachi("session", "list")

    boot(resume_session_id=_CHAT).chat("When does it start?")

    request = next(r for r in chosen.requests if r["stream"])
    said = [m["content"] for m in json.loads(request["body"])["messages"] if m["role"] == "user"]
    assert said[0] == "The harbor plan starts on Monday."
    assert "When does it start?" in said[-1]


def test_facts_schedules_spending_and_settings_are_kept(old_settings: str) -> None:
    assert "The launch code word is Marigold." in _hachi("memory", "search", "Marigold")
    assert "Morning report" in _hachi("schedule", "list")
    assert "3.0" in _hachi("config-get", "limits.max_session_cost_usd")
    store = SessionStore()
    assert store.get_daily_spend("2026-12-23") == pytest.approx(0.0175)
    store.shutdown()
    assert get_hachi_paths().global_config_toml.read_text(encoding="utf-8") == old_settings


def test_facts_that_0_4_0_had_no_time_to_save_are_saved(
    chosen: ModelServer, boot: Callable[..., AgentSession]
) -> None:
    session = boot()
    session.chat("Good morning.")
    chosen.wait_for("We deploy the billing service on Thursdays.")
    session.shutdown()

    paths = get_hachi_paths()
    index = MemoryIndex(memory_dir=paths.memory_dir, db_path=paths.memory_index_db)
    index.refresh()
    assert [found["content"] for found in index.search("billing")] == [SECRET]
