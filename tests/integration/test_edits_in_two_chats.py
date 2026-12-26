"""BB-1090: two chats of one gateway that edit a file at the same moment keep both changes."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

import pytest

from hachi.core.storage import CheckpointManager
from tests.integration.gateway_restarts import World, run_gateway, set_tier


def test_both_chats_get_their_edit(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_tier("guided", tmp_path)
    file = tmp_path / "list.txt"
    file.write_text("Milk\nBread\nEggs\n", encoding="utf-8")
    reached, go_on = threading.Event(), threading.Event()
    save = CheckpointManager.snapshot

    def _hold_the_first(self: CheckpointManager, path: Path, *, label: str = "") -> str | None:
        if not reached.is_set():  # Between the read of the file and the write.
            reached.set()
            assert go_on.wait(30)
        return save(self, path, label=label)

    monkeypatch.setattr(CheckpointManager, "snapshot", _hold_the_first)

    with run_gateway() as gateway, ThreadPoolExecutor(2) as pool:
        first, second = gateway.open_session(), gateway.open_session()
        where = {"path": str(file)}
        one = pool.submit(
            gateway.call_tool, first, "edit_file", old_text="Milk", new_text="Oat milk", **where
        )
        try:
            assert reached.wait(30)
            other = pool.submit(
                gateway.call_tool, second, "edit_file", old_text="Eggs", new_text="12 eggs", **where
            )
            wait([other], timeout=3)  # Long enough for a call that nothing holds back.
        finally:
            go_on.set()
        one.result()
        other.result()

    assert file.read_text(encoding="utf-8") == "Oat milk\nBread\n12 eggs\n"
