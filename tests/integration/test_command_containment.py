"""Reproduction tests: a timeout must stop the whole process tree, and output must be bounded.

Both bugs are in code that runs agent-written commands:

* ``SandboxExecutor.execute`` (src/hachi/core/security/_sandbox.py)
* ``_raw_run_terminal_command`` / ``_raw_run_shell_script`` (src/hachi/tools/os_tools.py)

They call ``subprocess.run(..., timeout=...)``. On timeout Python kills only the
direct child, so anything that child started keeps running. They also use
``capture_output=True``, which buffers all output in the parent's memory.

These tests use real processes (no mocks), because the bug lives in what the
operating system does, not in what Python calls.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from hachi.core.security._sandbox import SandboxExecutor
from hachi.tools.os_tools import _raw_run_shell_script

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="uses /proc to inspect process state",
)


def _is_running(pid: int) -> bool:
    """True if ``pid`` exists and is not a zombie (a zombie is already dead)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    # Format: "pid (name) STATE ..."; the state letter follows the last ")".
    state = stat.rsplit(")", 1)[1].split()[0]
    return state != "Z"


def _wait_until_dead(pids: list[int], seconds: float = 3.0) -> list[int]:
    """Poll until every pid is gone; return the pids still running after ``seconds``."""
    deadline = time.monotonic() + seconds
    alive = [p for p in pids if _is_running(p)]
    while alive and time.monotonic() < deadline:
        time.sleep(0.1)
        alive = [p for p in alive if _is_running(p)]
    return alive


def _read_pids(path: Path) -> list[int]:
    return [int(x) for x in path.read_text().split()]


def _cleanup(pids: list[int]) -> None:
    """Never leave test processes behind, even when the assertion fails."""
    for pid in pids:
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass


def test_sandbox_timeout_kills_the_script_and_its_children(tmp_path: Path) -> None:
    pidfile = tmp_path / "pids.txt"
    script = textwrap.dedent(
        f"""
        import os, subprocess, time
        child = subprocess.Popen(["sleep", "300"])
        with open({str(pidfile)!r}, "w") as f:
            f.write(f"{{os.getpid()}} {{child.pid}}")
        time.sleep(300)
        """
    )
    result = SandboxExecutor(sandbox_root=str(tmp_path / "sbx")).execute(script, timeout=4)
    assert result.exit_code == 124  # the sandbox says: timed out

    pids = _read_pids(pidfile)
    survivors = _wait_until_dead(pids)
    _cleanup(survivors)
    assert survivors == [], f"timed-out sandbox left processes running: {survivors}"


def test_shell_script_timeout_kills_background_children(tmp_path: Path) -> None:
    pidfile = tmp_path / "pids.txt"
    script = f"sleep 300 &\necho $! > {pidfile}\nwait\n"
    out = _raw_run_shell_script(script, cwd=str(tmp_path), timeout=2)
    assert "timed out" in out

    pids = _read_pids(pidfile)
    survivors = _wait_until_dead(pids)
    _cleanup(survivors)
    assert survivors == [], f"timed-out shell script left processes running: {survivors}"


def test_runaway_output_does_not_exhaust_parent_memory() -> None:
    """``yes`` prints forever. The tool must bound its buffer instead of
    growing until it hits MemoryError (which it then swallows into an
    empty "Error executing command: " message).

    Runs in a throwaway interpreter with a 1 GiB address-space cap.
    """
    code = textwrap.dedent(
        """
        import resource
        from pathlib import Path
        resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
        from hachi.tools.os_tools import _raw_run_terminal_command
        out = _raw_run_terminal_command("yes", timeout=3)
        # Read VmHWM from /proc/self/status rather than ru_maxrss: on Linux,
        # fork()+execve() inherits the parent pytest worker's pre-fork ru_maxrss,
        # which exceeds 300 MB once xdist workers load heavy modules earlier in
        # the session. VmHWM reflects this child process's actual post-exec peak.
        vmhwm_kb = next(
            int(line.split()[1])
            for line in Path("/proc/self/status").read_text().splitlines()
            if line.startswith("VmHWM:")
        )
        peak_mb = vmhwm_kb // 1024
        print(len(out), peak_mb, out.startswith("Error executing command"))
        """
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"parent died: {proc.stderr[-300:]}"
    size, peak_mb, errored = proc.stdout.split()
    assert errored == "False", "buffering the output crashed the tool (MemoryError)"
    assert int(peak_mb) < 300, f"parent used {peak_mb} MB buffering output"
    assert int(size) < 1_000_000, "tool result is not bounded"
