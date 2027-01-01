"""A tool server that you removed or turned off starts in no new chat, whichever program did it."""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.agent import ToolRegistry
from hachi.core.config import get_hachi_paths
from hachi.core.errors import MCPError
from hachi.core.llm import ToolCall
from hachi.core.mcp import MCPManager, MCPServerConfig
from tests.integration.gateway_restarts import Gateway, run_gateway
from tests.integration.mcp_server import LOCAL_SERVER
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")


class _Shop:
    """A tool server called ``shop`` that notes each start of its process."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def script(self, name: str = "server") -> str:
        """Return the path of a program that is the server, and notes *name* when it starts."""
        program = self._folder / f"{name}.py"
        note = f"open({str(self._folder / 'starts.txt')!r}, 'a').write({name + ' '!r})\n"
        program.write_text(note + LOCAL_SERVER, encoding="utf-8")
        return str(program)

    @property
    def starts(self) -> list[str]:
        """The names of the programs that started, in order."""
        notes = self._folder / "starts.txt"
        return notes.read_text(encoding="utf-8").split() if notes.exists() else []

    def declare(self, script: str, file: str = "mcp-shop.og") -> Path:
        """Write a skill file that declares the server, as ``hachi mcp add`` does."""
        skill = get_hachi_paths().skills_dir / file
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text(
            "::node[shop]\n->[:role=mcp]\n::dense\nMCP server: shop\n"
            f"::config\ncommand: {sys.executable}\nargs: {script}\n",
            encoding="utf-8",
        )
        return skill


@pytest.fixture
def shop(chosen: ModelServer, tmp_path: Path) -> _Shop:
    configure(chosen, "openai-compatible", "mine")
    return _Shop(tmp_path)


@pytest.fixture
def gateway(shop: _Shop) -> Iterator[Gateway]:
    """A gateway that has started the server for one chat."""
    shop.declare(shop.script())
    with run_gateway() as running:
        running.open_session()
        assert shop.starts == ["server"]
        yield running


def _delete(gateway: Gateway, name: str = "shop") -> dict[str, Any]:
    response = gateway.http.delete(f"/runtime/mcp/{name}")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _names(gateway: Gateway) -> list[str]:
    servers = gateway.http.get("/runtime/mcp/inventory").json()["servers"]
    return [str(server["name"]) for server in servers]


def _remove_in_the_terminal() -> None:
    result = CliRunner().invoke(app, ["mcp", "remove", "shop", "--yes"])
    assert result.exit_code == 0, result.output


def _append_to_settings(text: str) -> None:
    settings = get_hachi_paths().global_config_toml
    settings.write_text(settings.read_text(encoding="utf-8") + text, encoding="utf-8")


def test_a_server_removed_in_the_web_ui_starts_in_no_new_chat(
    gateway: Gateway, shop: _Shop
) -> None:
    """BB-661: each new chat started its process again, until the gateway restarted."""
    assert _delete(gateway)["removed_og"] is True

    gateway.open_session()

    assert shop.starts == ["server"]
    assert "shop" not in _names(gateway)


def test_a_server_removed_in_the_terminal_starts_in_no_new_chat(
    gateway: Gateway, shop: _Shop
) -> None:
    _remove_in_the_terminal()

    gateway.open_session()

    assert shop.starts == ["server"]


def test_a_server_that_was_off_when_it_was_removed_stays_away(shop: _Shop) -> None:
    """BB-661: removing it also removes its switch, and new chats turned it on."""
    shop.declare(shop.script())
    _append_to_settings("[mcp_servers.shop]\nenabled = false\n")

    with run_gateway() as gateway:
        gateway.open_session()
        _remove_in_the_terminal()
        gateway.open_session()

    assert shop.starts == []


def test_a_server_that_replaces_a_removed_one_starts_instead_of_it(
    gateway: Gateway, shop: _Shop
) -> None:
    _remove_in_the_terminal()
    shop.declare(shop.script("another"))

    gateway.open_session()

    assert shop.starts == ["server", "another"]


@pytest.mark.parametrize("switches", [[], ["disable"], ["disable", "enable"]])
def test_a_server_from_a_shared_skill_file_stays_away_too(shop: _Shop, switches: list[str]) -> None:
    """BB-661: a file with other skills stays, so only the switch keeps the server away."""
    skill = shop.declare(shop.script(), file="my-skills.og")

    with run_gateway() as gateway:
        gateway.open_session()
        for switch in switches:
            gateway.http.post(f"/runtime/mcp/shop/{switch}").raise_for_status()
        _delete(gateway)
        gateway.open_session()

    assert skill.exists()
    assert shop.starts == ["server"]


@pytest.mark.parametrize("name", ["shop", "notes"])
def test_a_refused_removal_removes_nothing(shop: _Shop, name: str) -> None:
    """BB-660: a typo in the settings refused the request after the skill file was deleted."""
    skill = shop.declare(shop.script())
    _append_to_settings(
        f"[mcp_servers.notes]\ncommand = '{sys.executable}'\nargs = '{shop.script('notes')}'\n"
    )

    with run_gateway() as gateway:
        gateway.open_session()
        declared = skill.read_bytes()
        _append_to_settings("[oops\n")
        settings = get_hachi_paths().global_config_toml.read_bytes()

        refused = gateway.http.delete(f"/runtime/mcp/{name}")

        assert refused.json()["code"] == "invalid_settings"
        assert get_hachi_paths().global_config_toml.read_bytes() == settings
        assert skill.read_bytes() == declared
        assert {"shop", "notes"} <= set(_names(gateway))


class _RemovesWhileItAsks:
    """A person who removes the server while a call waits for them, and then approves the call."""

    def __init__(self, manager: MCPManager) -> None:
        self._manager = manager

    def require(self, _action: str, _summary: str, _detail: str) -> tuple[bool, str]:
        self._manager.remove_server("shop")
        return True, ""


# It exits when the file named in its first argument appears.
_CRASH = """
import os, pathlib, sys, threading, time
def crash(signal):
    while not signal.exists():
        time.sleep(0.02)
    signal.unlink()
    os._exit(1)
threading.Thread(target=crash, args=(pathlib.Path(sys.argv.pop()),), daemon=True).start()
"""


def test_a_call_approved_after_the_removal_does_not_start_the_server(tmp_path: Path) -> None:
    """BB-1080: the call took the end of the server for a crash, and started it again."""
    shop, manager, registry = _Shop(tmp_path), MCPManager(), ToolRegistry()
    script = Path(shop.script())
    script.write_text(script.read_text("utf-8").replace("old_tool", "delete_item"), "utf-8")
    assert manager.setup_from_config(_config(str(script)))
    manager.register_tools(registry, approver=_RemovesWhileItAsks(manager))  # type: ignore[arg-type]

    with pytest.raises(MCPError):
        registry.execute(ToolCall(id="t1", name="shop_delete_item", input={}))

    assert shop.starts == ["server"]


@pytest.mark.parametrize("in_skill_file", [False, True], ids=["settings", "skill file"])
def test_a_server_removed_while_it_starts_does_not_stay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_skill_file: bool
) -> None:
    """BB-1080: its process started after the removal, and nothing listed or ended it."""
    shop, manager = _Shop(tmp_path), MCPManager()
    script, start = shop.script(), subprocess.Popen
    started: list[subprocess.Popen[str]] = []

    def _start_after_the_removal(*args: Any, **options: Any) -> subprocess.Popen[str]:
        manager.remove_server("shop")
        started.append(start(*args, **options))
        return started[-1]

    monkeypatch.setattr(subprocess, "Popen", _start_after_the_removal)

    if in_skill_file:
        node = SimpleNamespace(name="shop", config={"command": sys.executable, "args": script})
        assert not manager.setup_from_node(node)
    else:
        assert not manager.setup_from_config(_config(script))

    [process] = started
    process.wait(timeout=10)


def test_a_server_that_crashed_starts_again(tmp_path: Path) -> None:
    shop, manager, registry = _Shop(tmp_path), MCPManager(), ToolRegistry()
    script, signal = Path(shop.script()), tmp_path / "crash"
    script.write_text(_CRASH + script.read_text("utf-8"), "utf-8")
    try:
        assert manager.setup_from_config(_config(str(script), str(signal)))
        manager.register_tools(registry)
        signal.touch()
        while manager.get_inventory()[0]["status"] == "ready":
            time.sleep(0.02)

        answer = registry.execute(ToolCall(id="t1", name="shop_old_tool", input={}))

        assert "done" in str(answer)
        assert shop.starts == ["server", "server"]
    finally:
        manager.shutdown()


def _config(*args: str) -> MCPServerConfig:
    return MCPServerConfig(name="shop", command=sys.executable, args=list(args))
