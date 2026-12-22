"""A byte that isn't UTF-8, from another editor or a broken disk, costs one fact and no more."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from hachi.core.memory import FTS5MemoryProvider, MemoryIndex, MemoryNode, MemoryWriter

LATIN_1 = "The user likes café 2.".encode("latin-1")


@pytest.fixture
def provider(tmp_path: Path) -> FTS5MemoryProvider:
    """Memory with five profile facts, one of them saved again in another encoding."""
    index = MemoryIndex(tmp_path / "memory", tmp_path / "index.db")
    writer = MemoryWriter(tmp_path / "memory", graph_index=index)
    writer.write_nodes(
        [MemoryNode(f"likes-{n}", "preference", f"The user likes cafe {n}.") for n in range(5)]
    )
    path = tmp_path / "memory/profile.og"
    path.write_bytes(path.read_bytes().replace(b"The user likes cafe 2.", LATIN_1))
    index.refresh()
    provider = FTS5MemoryProvider()
    provider.attach_memory_files(index, writer)
    return provider


def test_the_other_facts_in_the_file_are_still_known(provider: FTS5MemoryProvider) -> None:
    """BB-388: one bad byte hid every fact in the file."""
    snapshot = provider.read_memory_snapshot()

    assert [n for n in range(5) if f"The user likes cafe {n}." in snapshot] == [0, 1, 3, 4]
    assert "The user likes caf\ufffd 2." in snapshot


def test_saving_and_deleting_still_work_and_keep_the_byte(
    provider: FTS5MemoryProvider, tmp_path: Path
) -> None:
    """BB-388: every save to the file failed, too."""
    saved = provider.save_profile_fact("user", "The user has a dog.", "identity")
    assert provider.delete("profile:likes-4")

    assert saved.startswith("profile:")
    content = (tmp_path / "memory/profile.og").read_bytes()
    assert LATIN_1 in content
    assert b"The user has a dog." in content
    assert b"cafe 4" not in content


def test_the_log_names_the_file_once(
    provider: FTS5MemoryProvider, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    index = MemoryIndex(tmp_path / "memory", tmp_path / "index.db")

    with caplog.at_level(logging.WARNING):
        index.refresh()
        index.refresh()

    [record] = caplog.records
    assert "profile.og" in record.getMessage()
    assert "UTF-8" in record.getMessage()
