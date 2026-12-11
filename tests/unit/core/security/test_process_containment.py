"""Tests for running commands with a bounded runtime and bounded output."""

import sys
from pathlib import Path

import pytest

from hachi.core.security import run_contained


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_finished_command_reports_output_and_exit_code(tmp_path: Path) -> None:
    result = run_contained(_python("print('hi'); raise SystemExit(3)"), cwd=tmp_path, timeout=30)

    assert (result.stdout, result.returncode, result.timed_out) == ("hi\n", 3, False)


def test_long_output_keeps_the_start_and_the_end(tmp_path: Path) -> None:
    code = "print('start' + 'x' * 10_000 + 'end')"

    result = run_contained(_python(code), cwd=tmp_path, timeout=30, max_output=100)

    assert result.stdout.startswith("start")
    assert result.stdout.endswith("end\n")
    assert "bytes truncated" in result.stdout
    assert len(result.stdout) < 200


def test_command_over_its_timeout_is_reported(tmp_path: Path) -> None:
    result = run_contained(_python("import time; time.sleep(60)"), cwd=tmp_path, timeout=1)

    assert result.timed_out


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX only")
def test_child_holding_the_output_open_counts_against_the_timeout(tmp_path: Path) -> None:
    result = run_contained(["sh", "-c", "sleep 60 &"], cwd=tmp_path, timeout=1)

    assert result.timed_out
