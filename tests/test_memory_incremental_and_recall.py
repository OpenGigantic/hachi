"""Tests for incremental MemoryIndex refresh, stopword graph recall, and scheduled gardener."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import hachi.og_engine.parser as og_parser
from hachi.core.config import HachiPaths
from hachi.core.memory import MemoryIndex, build_graph_recall_section
from hachi.core.runtime.maintenance import run_storage_maintenance
from hachi.core.storage import MaintenancePolicy

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _write_og(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def test_incremental_refresh_skips_unchanged_files_and_keeps_refresh_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unchanged .og files are not re-parsed and refreshed_at stays stable."""
    memory_dir = tmp_path / "memory"
    f1 = memory_dir / "profile.og"
    f2 = memory_dir / "projects.og"
    _write_og(f1, "::node[user-city]\n::role fact\n::dense\nLives in Pune.\n")
    _write_og(f2, "::node[proj-hachi]\n::role fact\n::dense\nBuilds Hachi agent.\n")

    parsed_files: list[str] = []
    real_parse = og_parser.parse_og_text

    def _counting_parse(raw_text: str, filepath: str):
        parsed_files.append(filepath)
        return real_parse(raw_text, filepath)

    monkeypatch.setattr(og_parser, "parse_og_text", _counting_parse)

    index = MemoryIndex(memory_dir, db_path=tmp_path / "memory_index.db")
    assert index.refresh() == 2
    assert len(parsed_files) == 2
    ts_first = index.read_refresh_time()

    # Second refresh with no file changes must parse zero files and keep refreshed_at.
    parsed_files.clear()
    assert index.refresh() == 2
    assert parsed_files == []
    assert index.read_refresh_time() == ts_first

    # Modify only f2: only f2 is re-parsed; f1 rows remain intact.
    _write_og(f2, "::node[proj-hachi]\n::role fact\n::dense\nBuilds Hachi v0.5.\n")
    st = f2.stat()
    os.utime(f2, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert index.refresh() == 2
    assert parsed_files == [str(f2)]
    assert index.read_refresh_time() != ts_first
    assert index.search("Pune")
    assert index.search("v0.5")

    # Remove f2: only f2 rows are deleted and f1 stays searchable without re-parsing f1.
    parsed_files.clear()
    f2.unlink()
    assert index.refresh() == 1
    assert parsed_files == []
    assert index.search("Pune")
    assert not index.search("v0.5")


def test_incremental_refresh_force_rebuilds_all_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """refresh(force=True) re-parses every file even when mtimes are unchanged."""
    memory_dir = tmp_path / "memory"
    f1 = memory_dir / "core_memory.og"
    _write_og(f1, "::node[fact-one]\n::role fact\n::dense\nAlpha fact.\n")

    parsed_files: list[str] = []
    real_parse = og_parser.parse_og_text

    def _counting_parse(raw_text: str, filepath: str):
        parsed_files.append(filepath)
        return real_parse(raw_text, filepath)

    monkeypatch.setattr(og_parser, "parse_og_text", _counting_parse)

    index = MemoryIndex(memory_dir, db_path=tmp_path / "memory_index.db")
    assert index.refresh() == 1
    parsed_files.clear()
    assert index.refresh(force=True) == 1
    assert parsed_files == [str(f1)]


def test_incremental_refresh_rechecks_files_with_valid_until_edges(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Files with valid_until edges are re-evaluated so expired facts drop out."""
    memory_dir = tmp_path / "memory"
    f1 = memory_dir / "temp.og"
    _write_og(
        f1,
        "::node[trip]\n->[:valid_until=2020-01-01]\n::role fact\n::dense\n"
        "In Berlin for conference.\n",
    )

    parsed_files: list[str] = []
    real_parse = og_parser.parse_og_text

    def _counting_parse(raw_text: str, filepath: str):
        parsed_files.append(filepath)
        return real_parse(raw_text, filepath)

    monkeypatch.setattr(og_parser, "parse_og_text", _counting_parse)

    index = MemoryIndex(memory_dir, db_path=tmp_path / "memory_index.db")
    assert index.refresh() == 0
    parsed_files.clear()
    # Because temp.og carries a valid_until edge, it is re-evaluated on refresh.
    assert index.refresh() == 0
    assert parsed_files == [str(f1)]


def test_graph_recall_filters_stopwords_and_skips_unrelated_queries(tmp_path: Path) -> None:
    """Stopword-only or unrelated prompts do not inject arbitrary recent graph nodes."""
    memory_dir = tmp_path / "memory"
    _write_og(
        memory_dir / "core_memory.og",
        "::node[postgres-migration]\n::role fact\n::keywords postgres migration\n"
        "::dense\nDatabase uses PostgreSQL 16 with pgvector.\n",
    )

    # Pure greeting / stopwords must not match or fall back to arbitrary nodes.
    assert build_graph_recall_section("hello what is this?", memory_dir) == ""
    assert build_graph_recall_section("unrelated banana topic", memory_dir) == ""

    # Meaningful token overlap returns the relevant node.
    matched = build_graph_recall_section("How is our postgres migration going?", memory_dir)
    assert "PostgreSQL 16" in matched


def test_graph_recall_matches_words_in_any_script(tmp_path: Path) -> None:
    """A non-Latin query still matches a graph node, as it did before token filtering."""
    memory_dir = tmp_path / "memory"
    _write_og(
        memory_dir / "core_memory.og",
        "::node[home-city]\n::role fact\n::keywords पुणे\n"
        "::dense\nपुणे में रहता है।\n",
    )

    matched = build_graph_recall_section("मुझे पुणे में रहने की जगह बताओ", memory_dir)

    assert "पुणे" in matched


def test_storage_maintenance_runs_memory_gardener(tmp_path: Path) -> None:
    """run_storage_maintenance invokes MemoryGardener and writes pending_diffs.json."""
    paths = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        state_dir=tmp_path / "state",
        cache_dir=tmp_path / "cache",
    )
    _write_og(
        paths.memory_dir / "a.og",
        "::node[shared-fact]\n::dense\nFirst copy of fact.\n",
    )
    _write_og(
        paths.memory_dir / "b.og",
        "::node[shared-fact]\n::dense\nSecond copy of fact.\n",
    )

    report = run_storage_maintenance(
        paths,
        MaintenancePolicy(
            sessions_retention_days=0,
            runs_retention_days=0,
            dead_letter_retention_days=0,
            files_retention_days=0,
            checkpoint_wal=False,
            vacuum=False,
        ),
    )

    assert report.gardener_auto_applied == 1
    assert (paths.memory_dir / "pending_diffs.json").exists()
