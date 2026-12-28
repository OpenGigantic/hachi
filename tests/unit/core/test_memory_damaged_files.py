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


def test_a_file_that_ends_in_zeros_is_named(
    index: MemoryIndex, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-550: the header at the top made the file look fine."""
    profile = tmp_path / "memory/profile.og"
    header = profile.read_text(encoding="utf-8").partition("::node")[0]
    profile.write_text(header + "\0" * 400, encoding="utf-8")

    [warning] = _warnings(index, caplog)

    assert "backup" in warning


def test_a_file_that_is_damaged_again_is_named_again(
    index: MemoryIndex, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-550: in a gateway that runs for weeks, the second time went by without a word."""
    profile = tmp_path / "memory/profile.og"
    good = profile.read_text(encoding="utf-8")
    for content in ("", good, ""):
        profile.write_text(content, encoding="utf-8")
        index.refresh()

    assert len(caplog.records) == 2


def test_a_file_with_only_comments_is_fine(
    index: MemoryIndex, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-550: Hachi told people to restore a file that they had just started."""
    (tmp_path / "memory/profile.og").write_text("# My notes\n\n# Nothing yet\n", "utf-8")

    assert _warnings(index, caplog) == []


def test_a_fact_right_after_a_byte_order_mark_is_found(
    index: MemoryIndex, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-550: Notepad can put this mark at the start of a file, and the first fact was lost."""
    profile = tmp_path / "memory/profile.og"
    fact = profile.read_text(encoding="utf-8").partition("::node")
    profile.write_text("".join(fact[1:]), encoding="utf-8-sig")

    assert index.refresh() == 2
    assert caplog.records == []

    MemoryWriter(tmp_path / "memory", graph_index=index).forget_fact("profile:likes-tea")
    assert "likes-tea" not in profile.read_text(encoding="utf-8")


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
