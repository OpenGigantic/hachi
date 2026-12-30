"""`hachi daemon install` over a service that is already installed."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hachi.daemon import DaemonConfig, DaemonInstaller

_OLD_COMMAND = "hachi gateway --host 127.0.0.1 --port 9000 --runtime"
_NEW_COMMAND = "hachi gateway --host 127.0.0.1 --port 8787 --runtime --web-ui"


class _ServiceManager:
    """The one service of launchd, systemd, or the Task Scheduler, and the command it runs.

    It takes the commands that Hachi gives to `launchctl`, `systemctl`, and `schtasks`, and does
    with the service file what each of them does.
    """

    def __init__(self, home: Path, *, installed: str = "", running: str = "") -> None:
        self._launch_agent = home / "Library/LaunchAgents/ai.hachi.gateway.plist"
        self._unit = home / ".config/systemd/user/hachi.service"
        self._loaded = installed
        self.running = running

    def __call__(self, command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        actions: dict[str, Callable[[list[str]], bool]] = {
            "launchctl": self._launchctl,
            "systemctl": self._systemctl,
            "schtasks": self._schtasks,
        }
        if not actions[command[0]](command[1:]):
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    def _launchctl(self, arguments: list[str]) -> bool:
        if arguments[0] == "unload":
            self._loaded = self.running = ""
        elif arguments[0] == "load" and not self._loaded:
            # launchd ignores the file of a service that is already loaded.
            self._loaded = self.running = _command_in(self._launch_agent.read_text("utf-8"))
        return True

    def _systemctl(self, arguments: list[str]) -> bool:
        action = arguments[1]
        if action == "daemon-reload":
            self._loaded = _command_in(self._unit.read_text("utf-8"))
        elif action == "restart":
            self.running = self._loaded
        elif action == "start" or "--now" in arguments:
            # A unit that runs already goes on with the command that it was started with.
            self.running = self.running or self._loaded
        return True

    def _schtasks(self, arguments: list[str]) -> bool:
        action = arguments[0]
        if action == "/create":
            task_file = Path(arguments[arguments.index("/xml") + 1])
            self._loaded = _command_in(task_file.read_text("utf-16"))
            return True
        if not self._loaded:
            return False
        if action == "/end":
            self.running = ""
        elif action == "/run":
            # The task ignores a new start while it runs.
            self.running = self.running or self._loaded
        return True


def _command_in(service_file: str) -> str:
    """Return the gateway command that a service file names."""
    text = " ".join(re.sub("</?string>", " ", service_file).split())
    command = re.search(r"hachi gateway(?: --[a-z-]+(?: [\d.]+)?)+", text)
    assert command is not None, service_file
    return command[0]


@pytest.fixture(params=["darwin", "linux", "win32"])
def system(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Each system that Hachi can install a service on."""
    monkeypatch.setattr(sys, "platform", request.param)
    monkeypatch.setattr(shutil, "which", lambda _name: "/opt/hachi/bin/hachi")
    return str(request.param)


def _install(services: _ServiceManager, home: Path) -> str:
    return DaemonInstaller(DaemonConfig(log_path=home / "gateway.log"), runner=services).install()


@pytest.mark.usefixtures("system")
def test_an_old_service_that_runs_is_replaced_and_restarted(isolated_hachi_home: Path) -> None:
    """BB-1463: the old command ran on until the next login, without the web UI."""
    services = _ServiceManager(isolated_hachi_home, installed=_OLD_COMMAND, running=_OLD_COMMAND)

    _install(services, isolated_hachi_home)

    assert services.running == _NEW_COMMAND


@pytest.mark.usefixtures("system")
def test_an_old_service_that_was_stopped_starts_again(isolated_hachi_home: Path) -> None:
    services = _ServiceManager(isolated_hachi_home, installed=_OLD_COMMAND)

    _install(services, isolated_hachi_home)

    assert services.running == _NEW_COMMAND


def test_the_first_installation_starts_the_service_where_it_says_so(
    system: str, isolated_hachi_home: Path
) -> None:
    services = _ServiceManager(isolated_hachi_home)

    said = _install(services, isolated_hachi_home)

    if system == "win32":
        assert "Gateway will start at next logon" in said
        assert services.running == ""
    else:
        assert "Gateway will start now" in said
        assert services.running == _NEW_COMMAND
