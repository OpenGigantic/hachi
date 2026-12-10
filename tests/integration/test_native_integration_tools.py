"""Native integration tools keep the session's action approver after boot (BB-188)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

import hachi.core.config._loader
import hachi.core.config._paths
import hachi.gateway.orchestrator
import hachi.gateway.workspace
from hachi.core.config import HachiPaths

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HachiPaths:
    """Give the session Hachi folders of its own, with Google enabled and configured."""
    isolated = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    for module in (
        hachi.core.config._paths,
        hachi.core.config._loader,
        hachi.gateway.orchestrator,
        hachi.gateway.workspace,
    ):
        monkeypatch.setattr(module, "get_hachi_paths", lambda: isolated)
    isolated.config_dir.mkdir(parents=True)
    isolated.global_config_toml.write_text(
        '[memory]\nbackend = "fts5_only"\n\n'
        "[capabilities.google]\nenabled = true\nconfigured = true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client.apps.googleusercontent.com")
    return isolated


def test_google_tools_keep_the_session_approver_when_google_is_connected(
    paths: HachiPaths,
) -> None:
    session = hachi.gateway.orchestrator.boot_agent()
    try:
        send_email = session.loop.registry._tools["google_send_email"]
        # A Google tool without the session's approver refuses every destructive action.
        assert send_email.__self__.client.approver is not None
    finally:
        session.shutdown()


def test_google_tools_have_the_session_approver_without_the_capability(
    paths: HachiPaths,
) -> None:
    """Only the tool catalog mounts Google here, and it wires the approver."""
    paths.global_config_toml.write_text('[memory]\nbackend = "fts5_only"\n', encoding="utf-8")
    session = hachi.gateway.orchestrator.boot_agent()
    try:
        send_email = session.loop.registry._tools["google_send_email"]
        # A Google tool without the session's approver refuses every destructive action.
        assert send_email.__self__.client.approver is not None
    finally:
        session.shutdown()
