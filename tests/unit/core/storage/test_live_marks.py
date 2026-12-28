"""A mark shows other processes what a running one holds, and ends with it (BB-681)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from hachi.core.storage import LiveMarks

_HOLD = """
import sys
from pathlib import Path
from hachi.core.storage import LiveMarks
with LiveMarks(Path(sys.argv[1])).hold(sys.argv[2], int(sys.argv[3])):
    print("held", flush=True)
    sys.stdin.read()
"""


def test_a_mark_lasts_as_long_as_its_block(tmp_path: Path) -> None:
    marks = LiveMarks(tmp_path / "marks")
    assert not marks.is_held("chat")

    with marks.hold("chat"):
        assert marks.is_held("chat")
        assert not marks.is_held_elsewhere("chat")
        assert not marks.is_held("another chat")

    assert not marks.is_held("chat")


def test_a_mark_ends_with_a_process_that_is_killed(tmp_path: Path) -> None:
    marks = LiveMarks(tmp_path)
    other = _hold_in_another_process(tmp_path, "chat")
    assert marks.is_held_elsewhere("chat")

    other.kill()
    other.wait()

    assert not marks.is_held("chat")
    assert [file.name for file in tmp_path.iterdir()] == ["all.lock"]


def test_the_holder_with_the_highest_rank_counts(tmp_path: Path) -> None:
    marks = LiveMarks(tmp_path)
    with marks.hold("chat", 1):
        other = _hold_in_another_process(tmp_path, "chat", 2)
        try:
            assert marks.is_held_elsewhere("chat")
            with marks.hold("chat", 3):
                assert not marks.is_held_elsewhere("chat")
        finally:
            other.kill()
            other.wait()

        assert marks.is_held("chat")
        assert not marks.is_held_elsewhere("chat")


def _hold_in_another_process(folder: Path, key: str, rank: int = 0) -> subprocess.Popen[str]:
    process = subprocess.Popen(
        [sys.executable, "-c", _HOLD, str(folder), key, str(rank)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    assert process.stdout.readline() == "held\n"
    return process
