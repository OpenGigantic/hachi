"""A memory file that Hachi can't use is named in the log, because its facts are missing."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from hachi.core.memory import MemoryIndex, MemoryNode, MemoryWriter


@pytest.fixture
def index(tmp_path: Path) -> MemoryIndex:
    """Memory with one fact about the user, and one about work."""
    index = MemoryIndex(tmp_path / "memory", tmp_path / "index.db")
    MemoryWriter(tmp_path / "memory", graph_index=index).write_nodes(
        [
            MemoryNode("likes-tea", "preference", "The user likes tea."),
            MemoryNode("deploy-day", "fact", "The billing service deploys on Thursdays."),
        ]
    )
    assert index.refresh() == 2
    return index


def _warnings(index: MemoryIndex, caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return what the log says when memory is read twice."""
    with caplog.at_level(logging.WARNING):
        assert index.refresh() == 1
        assert index.refresh() == 1
    return [record.getMessage() for record in caplog.records]


@pytest.mark.parametrize(
    "content", ["", "\0" * 400, "Buy milk.\n"], ids=["empty", "zeros", "other text"]
)
def test_a_file_without_any_memory_in_it_is_named_once(
    index: MemoryIndex, tmp_path: Path, caplog: pytest.LogCaptureFixture, content: str
) -> None:
    """BB-538: after a power cut a file can be empty or full of zeros."""
    (tmp_path / "memory/profile.og").write_text(content, encoding="utf-8")

    [warning] = _warnings(index, caplog)

    assert "profile.og" in warning
    assert "backup" in warning


def test_a_file_that_cannot_be_read_is_named_once(
    index: MemoryIndex, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-538: its facts were gone, and only a debug line said so."""
    (tmp_path / "memory/profile.og").unlink()
    (tmp_path / "memory/profile.og").mkdir()

    [warning] = _warnings(index, caplog)

    assert "profile.og" in warning


def test_a_file_whose_facts_are_all_deleted_is_fine(
    index: MemoryIndex, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    MemoryWriter(tmp_path / "memory", graph_index=index).forget_fact("profile:likes-tea")

    assert _warnings(index, caplog) == []
