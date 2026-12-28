"""Several Hachi processes save facts at the same time, as a gateway and the CLI can."""

from __future__ import annotations

import multiprocessing
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.memory import MemoryIndex, MemoryNode, MemoryWriter

if TYPE_CHECKING:
    from multiprocessing.synchronize import Barrier

WRITERS = ("cli", "gateway", "worker", "tui")
FACTS_EACH = 25


def _open(root: Path) -> tuple[MemoryIndex, MemoryWriter]:
    index = MemoryIndex(root / "memory", root / "index.db")
    return index, MemoryWriter(root / "memory", graph_index=index)


def _save_facts(root: Path, who: str, start: Barrier) -> None:
    _, writer = _open(root)
    start.wait(timeout=60)
    for n in range(FACTS_EACH):
        writer.write_nodes([MemoryNode(f"{who}-{n}", "preference", f"Fact {n} from {who}.")])


def test_facts_that_processes_save_at_once_are_all_kept(tmp_path: Path) -> None:
    """BB-387: each process wrote the file it had read, without what the others had added."""
    context = multiprocessing.get_context("spawn")
    start = context.Barrier(len(WRITERS))
    processes = [
        context.Process(target=_save_facts, args=(tmp_path, who, start)) for who in WRITERS
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=120)

    assert [process.exitcode for process in processes] == [0] * len(WRITERS)
    index, _ = _open(tmp_path)
    found = {row["content"] for row in index.read_file_nodes("profile", 1000)}
    assert found == {f"Fact {n} from {who}." for who in WRITERS for n in range(FACTS_EACH)}


def test_the_lock_stays_out_of_the_folder_that_people_sync(tmp_path: Path) -> None:
    _, writer = _open(tmp_path)

    writer.write_nodes([MemoryNode("dog", "preference", "The user has a dog.")])

    assert [path.name for path in (tmp_path / "memory").iterdir()] == ["profile.og"]
