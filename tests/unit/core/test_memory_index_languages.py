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


# Each pair is a sentence of a script without spaces between words, and a part of it.
_PARTS_OF_UNSPACED_TEXT = [
    ("我女儿住在北京，喜欢吃饺子。", "北京"),
    ("我女儿住在北京，喜欢吃饺子。", "谁住在北京？"),
    ("私の娘は東京に住んでいます。", "東京"),
    ("私の娘は東京に住んでいます。", "娘はどこにいますか"),
    ("ลูกสาวของฉันอยู่ที่กรุงเทพมหานคร", "กรุงเทพ"),
    ("ลูกสาวของฉันอยู่ที่กรุงเทพมหานคร", "ลูกสาวอยู่ไหน"),
    ("កូនស្រីរបស់ខ្ញុំរស់នៅភ្នំពេញ", "ភ្នំពេញ"),
    ("ကျွန်တော့်သမီးသည်ရန်ကုန်တွင်နေသည်", "ရန်ကုန်"),
    ("ລູກສາວຂອງຂ້ອຍຢູ່ວຽງຈັນ", "ວຽງຈັນ"),
    ("제 딸은 서울에 살고 있어요.", "서울"),
    ("我在Google工作。", "Google"),
]


@pytest.mark.parametrize(("fact", "question"), _PARTS_OF_UNSPACED_TEXT)
def test_a_part_of_text_without_spaces_is_found(tmp_path: Path, fact: str, question: str) -> None:
    """BB-401: a sentence without spaces was one word, so only the whole of it was found."""
    index = _index(tmp_path, fact, "The user likes tea.", "用户喜欢喝茶。", "ผู้ใช้ชอบดื่มชา")

    assert index.search(question)[0]["content"] == fact


def test_text_without_spaces_isnt_found_by_letters_in_another_order(tmp_path: Path) -> None:
    index = _index(tmp_path, "我女儿住在北京。")

    assert index.search("京北") == []


def test_an_index_that_keeps_unspaced_text_whole_is_replaced(tmp_path: Path) -> None:
    """BB-401: an index from before the fix answers wrongly until it is built again."""
    tokenizer = "porter unicode61 categories 'L* N* Co Mn Mc'"
    with closing(sqlite3.connect(tmp_path / "index.db")) as conn, conn:
        conn.execute(
            f'CREATE VIRTUAL TABLE mem_fts USING fts5(node_id, text, tokenize="{tokenizer}")'
        )
        conn.execute("INSERT INTO mem_fts VALUES ('old:fact', '我女儿住在北京。')")
    MemoryIndex(memory_dir=tmp_path / "memory", db_path=tmp_path / "index.db")

    with closing(sqlite3.connect(tmp_path / "index.db")) as conn:
        assert conn.execute("SELECT count(*) FROM mem_fts").fetchone() == (0,)
    assert len(_index(tmp_path, "我女儿住在北京。").search("北京")) == 1


def test_a_replaced_index_is_searchable_before_the_next_refresh(tmp_path: Path) -> None:
    """BB-401: a background job opens the index without a refresh."""
    index = _index(tmp_path, "我女儿住在北京。")
    with closing(sqlite3.connect(index.db_path)) as conn, conn:
        conn.execute("DROP TABLE mem_fts")
        conn.execute("CREATE VIRTUAL TABLE mem_fts USING fts5(node_id, text)")

    reopened = MemoryIndex(memory_dir=tmp_path / "memory", db_path=index.db_path)

    assert [found["content"] for found in reopened.search("北京")] == ["我女儿住在北京。"]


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


def test_version_0_4_0_can_still_fill_and_search_the_index(tmp_path: Path) -> None:
    """BB-577: after going back to 0.4.0, each of its chats ended with an error."""
    index = _index(tmp_path, "The launch code word is Marigold.")

    with closing(sqlite3.connect(index.db_path)) as conn, conn:  # The statements of 0.4.0.
        conn.execute("DELETE FROM mem_fts")
        conn.execute("DELETE FROM mem_nodes")
        conn.execute(
            "INSERT OR REPLACE INTO mem_nodes"
            " (node_id, file_stem, node_type, name, keywords, dense, updated_at)"
            " VALUES ('profile:tea', 'profile', 'fact', 'tea', '', 'The user likes tea.', '2026')"
        )
        conn.execute("INSERT INTO mem_fts (node_id, text) VALUES ('profile:tea', 'likes tea')")
        found = conn.execute(
            "SELECT n.dense FROM mem_fts AS f JOIN mem_nodes n ON n.node_id = f.node_id"
            " WHERE mem_fts MATCH 'tea' ORDER BY bm25(mem_fts)"
        ).fetchall()
    assert found == [("The user likes tea.",)]

    updated = MemoryIndex(memory_dir=tmp_path / "memory", db_path=index.db_path)
    updated.refresh()
    assert len(updated.search("Marigold")) == 1
    assert updated.search("tea") == []
