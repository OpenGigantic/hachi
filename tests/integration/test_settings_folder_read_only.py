"""Hachi runs with a settings folder that it can't write to, and says so when it can't save."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths, save_permission_tier
from tests.integration.gateway_restarts import run_gateway
from tests.integration.model_server import ModelServer, configure

pytestmark = [
    pytest.mark.usefixtures("decoy"),
    pytest.mark.skipif(
        os.name == "nt" or os.geteuid() == 0, reason="Modes don't close a folder here."
    ),
]

SERVER = "::node[shop]\n->[:role=mcp]\n::dense\nMCP server: shop\n::config\ncommand: shop\n"


@pytest.fixture
def settings_folder(chosen: ModelServer) -> Iterator[Path]:
    """The folder after a first chat, without a lock file in it, as an image can have it."""
    configure(chosen, "openai-compatible", "mine")
    save_permission_tier("guided")
    assert _run("run", "Hello").exit_code == 0
    folder = get_hachi_paths().config_dir
    for lock in folder.glob("*.lock"):
        lock.unlink()
    folder.chmod(0o555)
    yield folder
    folder.chmod(0o755)


def _run(*command: str) -> Result:
    return CliRunner().invoke(app, list(command))


def _files(folder: Path) -> dict[str, bytes]:
    return {file.name: file.read_bytes() for file in folder.iterdir() if file.is_file()}


def test_a_chat_in_the_terminal_works(settings_folder: Path, chosen: ModelServer) -> None:
    """BB-663: every start took the lock of the settings, which is a file in that folder."""
    result = _run("run", "Hello")

    assert result.exit_code == 0, result.output
    assert chosen.answer in result.output


def test_a_chat_in_the_web_ui_works(settings_folder: Path, chosen: ModelServer) -> None:
    """BB-663: the web chat answered that an unexpected error occurred."""
    with run_gateway() as gateway:
        assert gateway.say(gateway.open_session(), "Hello") == chosen.answer


@pytest.mark.parametrize(
    "command",
    [
        ("config-set", "provider.model", "new"),
        ("config-set", "safety_tier", "sandbox"),
        ("permissions", "--tier", "sandbox"),
        ("permissions", "--block", "/x"),
        ("setup", "--permission-tier", "sandbox"),
        ("mcp", "remove", "shop", "--yes"),
    ],
    ids=" ".join,
)
def test_a_command_that_cannot_save_says_why(
    settings_folder: Path, command: tuple[str, ...]
) -> None:
    """BB-663: the command ended in a traceback, and ``mcp remove`` had deleted the file."""
    server = get_hachi_paths().skills_dir / "mcp-shop.og"
    server.parent.mkdir(parents=True, exist_ok=True)
    server.write_text(SERVER, encoding="utf-8")
    before = _files(settings_folder)

    result = _run(*command)

    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    text = " ".join(result.output.split())
    assert "Hachi can't change" in text
    assert "Permission denied" in text
    assert _files(settings_folder) == before
    assert server.read_text(encoding="utf-8") == SERVER


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/config/permissions", {"permissions": {"tier": "sandbox"}}),
        ("POST", "/config/permissions/folders", {"path": "/x"}),
        ("PUT", "/config/limits", {"daily_cap_usd": 5}),
    ],
)
def test_the_web_ui_that_cannot_save_says_why(
    settings_folder: Path, method: str, path: str, body: dict[str, object]
) -> None:
    before = _files(settings_folder)

    with run_gateway() as gateway:
        refused = gateway.http.request(method, path, json=body)

    assert refused.status_code in (400, 500)
    assert "Hachi can't change" in refused.json()["message"]
    assert "Permission denied" in refused.json()["message"]
    assert _files(settings_folder) == before


@pytest.mark.parametrize("command", [("--tier", "sandbox"), ("--block", "/x")], ids=" ".join)
def test_a_link_into_a_folder_that_cannot_be_written_says_why(
    chosen: ModelServer, tmp_path: Path, command: tuple[str, ...]
) -> None:
    configure(chosen, "openai-compatible", "mine")
    save_permission_tier("guided")
    link = get_hachi_paths().permissions_file
    kept_elsewhere = tmp_path / "closed" / "rules.og"
    kept_elsewhere.parent.mkdir()
    link.replace(kept_elsewhere)
    link.symlink_to(kept_elsewhere)
    before = kept_elsewhere.read_bytes()
    kept_elsewhere.parent.chmod(0o555)
    try:
        result = _run("permissions", *command)
    finally:
        kept_elsewhere.parent.chmod(0o755)

    assert result.exit_code == 1
    assert f"Hachi can't change {kept_elsewhere.resolve()}" in result.output
    assert kept_elsewhere.read_bytes() == before
