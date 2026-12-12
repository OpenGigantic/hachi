"""Windows: a timeout must stop the whole process tree, including the command's descendants."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from hachi.core.security._process_containment import run_contained

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="uses Windows process APIs")

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def _is_running(pid: int) -> bool:
    """True if ``pid`` is a live process."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
            return False
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _wait_until_dead(pids: list[int], seconds: float = 5.0) -> list[int]:
    """Poll until every pid is gone; return the pids still running after ``seconds``."""
    deadline = time.monotonic() + seconds
    alive = [p for p in pids if _is_running(p)]
    while alive and time.monotonic() < deadline:
        time.sleep(0.1)
        alive = [p for p in alive if _is_running(p)]
    return alive


def _cleanup(pids: list[int]) -> None:
    """Never leave test processes behind, even when the assertion fails."""
    for pid in pids:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, check=False)


def test_timeout_kills_the_command_and_its_children(tmp_path: Path) -> None:
    pidfile = tmp_path / "pids.txt"
    script = textwrap.dedent(
        f"""
        import os, subprocess, sys, time
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        with open({str(pidfile)!r}, "w") as f:
            f.write(f"{{os.getpid()}} {{child.pid}}")
        time.sleep(300)
        """
    )
    result = run_contained([sys.executable, "-c", script], cwd=tmp_path, timeout=8)
    assert result.timed_out

    pids = [int(x) for x in pidfile.read_text().split()]
    survivors = _wait_until_dead(pids)
    _cleanup(survivors)
    assert survivors == [], f"timed-out command left processes running: {survivors}"


def test_normal_command_still_returns_its_output(tmp_path: Path) -> None:
    result = run_contained([sys.executable, "-c", "print('hello')"], cwd=tmp_path, timeout=30)
    assert not result.timed_out
    assert result.returncode == 0
    assert result.stdout.strip() == "hello"


def test_background_process_is_ended_when_the_command_exits_normally(tmp_path: Path) -> None:
    pidfile = tmp_path / "pids.txt"
    script = textwrap.dedent(
        f"""
        import subprocess, sys
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(300)"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        with open({str(pidfile)!r}, "w") as f:
            f.write(str(child.pid))
        """
    )
    result = run_contained([sys.executable, "-c", script], cwd=tmp_path, timeout=30)
    assert not result.timed_out
    assert result.returncode == 0

    pids = [int(pidfile.read_text())]
    survivors = _wait_until_dead(pids)
    _cleanup(survivors)
    assert survivors == [], f"command exited but left a process running: {survivors}"
