"""The keyword index over the memory files finds words in any script."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from hachi.core.memory import MemoryIndex, MemoryNode, MemoryWriter


def _index(tmp_path: Path, *facts: str) -> MemoryIndex:
    index = MemoryIndex(memory_dir=tmp_path / "memory", db_path=tmp_path / "index.db")
    writer = MemoryWriter(tmp_path / "memory", graph_index=index)
    writer.write_nodes([MemoryNode(f"fact-{n}", "fact", text) for n, text in enumerate(facts)])
    return index


@pytest.mark.parametrize(
    ("fact", "question"),
    [
        ("उपयोगकर्ता को मूंगफली से एलर्जी है।", "मूंगफली खा सकते हैं?"),
        ("பயனருக்கு வேர்க்கடலை ஒவ்வாமை உள்ளது.", "வேர்க்கடலை சாப்பிடலாமா?"),
        ("Пользователь живёт в Казани.", "Казани"),
    ],
)
def test_a_fact_in_another_script_is_found(tmp_path: Path, fact: str, question: str) -> None:
    index = _index(tmp_path, fact, "The user likes tea.")

    assert [row["content"] for row in index.search(question)] == [fact]


def test_an_index_from_an_older_version_is_rebuilt(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "index.db")) as conn, conn:
        conn.execute(
            "CREATE VIRTUAL TABLE mem_fts USING fts5(node_id, text, tokenize='porter ascii')"
        )

    index = _index(tmp_path, "उपयोगकर्ता को मूंगफली से एलर्जी है।")

    assert len(index.search("मूंगफली")) == 1


def test_a_search_result_says_when_the_fact_was_written(tmp_path: Path) -> None:
    index = _index(tmp_path)
    writer = MemoryWriter(tmp_path / "memory", graph_index=index)
    writer.write_nodes(
        [MemoryNode("tea", "fact", "The user likes tea.", updated="2026-03-02T09:30:00Z")]
    )

    assert index.search("tea")[0]["timestamp"] == "2026-03-02T09:30:00Z"


def test_a_fact_added_by_hand_has_the_time_its_file_was_edited(tmp_path: Path) -> None:
    index = _index(tmp_path)
    memory = tmp_path / "memory"
    memory.mkdir(exist_ok=True)
    (memory / "notes.og").write_text(
        "::graph[notes]\n\n::node[tea]\n->[:role=fact]\nThe user likes tea.\n::end\n",
        encoding="utf-8",
    )
    os.utime(memory / "notes.og", (1_700_000_000, 1_700_000_000))
    index.refresh()

    assert index.search("tea")[0]["timestamp"].startswith("2023-11-14")
