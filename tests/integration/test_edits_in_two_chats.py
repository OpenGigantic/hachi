"""BB-1090: two chats of one gateway that edit a file at the same moment keep both changes."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path

from hachi.core.config import get_hachi_paths
from hachi.core.storage import file_lock
from tests.integration.gateway_restarts import World, run_gateway, set_tier


def _count_undo_copies() -> int:
    return len(list(get_hachi_paths().checkpoints_dir.glob("snapshots/*.bin")))


def _wait_for_copies(count: int, call: Future[str], seconds: float) -> None:
    """Wait until there are *count* undo copies, at most *seconds* while *call* runs."""
    for _ in range(int(seconds / 0.02)):
        if _count_undo_copies() >= count or wait([call], timeout=0.02).done:
            return


def test_both_chats_get_their_edit(world: World, tmp_path: Path) -> None:
    set_tier("guided", tmp_path)
    file = tmp_path / "list.txt"
    file.write_text("Milk\nBread\nEggs\n", encoding="utf-8")
    where = {"path": str(file)}

    with run_gateway() as gateway, ThreadPoolExecutor(2) as pool:
        first, second = gateway.open_session(), gateway.open_session()
        # An edit reads the file, saves a copy for the undo, adds it to this index, and writes.
        # While the test holds the index, the first edit stops between its read and its write.
        with file_lock(get_hachi_paths().checkpoints_dir / "index.json"):
            one = pool.submit(
                gateway.call_tool, first, "edit_file", old_text="Milk", new_text="Oat milk", **where
            )
            _wait_for_copies(1, one, 30)
            assert _count_undo_copies() == 1
            other = pool.submit(
                gateway.call_tool, second, "edit_file", old_text="Eggs", new_text="12 eggs", **where
            )
            _wait_for_copies(2, other, 3)  # An edit that nothing holds back gets this far.
        one.result()
        other.result()

    assert file.read_text(encoding="utf-8") == "Oat milk\nBread\n12 eggs\n"
