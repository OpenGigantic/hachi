"""Unit tests for scripts/ci_test_shards.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.ci_test_shards import discover_test_files, partition_shards, select_shard


def test_discover_and_partition_covers_every_test_file_once(tmp_path: Path) -> None:
    """Shards are pairwise disjoint and cover every pytest file under root."""
    (tmp_path / "conftest.py").write_text("# helper\n", encoding="utf-8")
    (tmp_path / "helpers.py").write_text("# not a test\n", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "test_ignored.py").write_text("pass\n", encoding="utf-8")
    web_ui_dir = tmp_path / "e2e" / "web_ui"
    web_ui_dir.mkdir(parents=True)
    (web_ui_dir / "test_browser_only.py").write_text("pass\n", encoding="utf-8")

    expected: set[Path] = set()
    for idx in range(12):
        path = tmp_path / f"test_mod_{idx:02d}.py"
        path.write_text("x" * ((idx + 1) * 200), encoding="utf-8")
        expected.add(path)
    nested = tmp_path / "sub" / "extra_test.py"
    nested.parent.mkdir()
    nested.write_text("y" * 1500, encoding="utf-8")
    expected.add(nested)

    discovered = discover_test_files(tmp_path)
    assert set(discovered) == expected

    shards = partition_shards(discovered, 4)
    assert len(shards) == 4
    combined = [p for bucket in shards for p in bucket]
    assert len(combined) == len(expected)
    assert set(combined) == expected


def test_partition_balances_large_files_across_shards(tmp_path: Path) -> None:
    """Large test modules are spread across separate shards rather than stacked."""
    big_files = []
    for idx in range(4):
        path = tmp_path / f"test_big_{idx}.py"
        path.write_text("b" * 20_000, encoding="utf-8")
        big_files.append(path)
    for idx in range(4):
        (tmp_path / f"test_small_{idx}.py").write_text("s" * 100, encoding="utf-8")

    shards = partition_shards(discover_test_files(tmp_path), 4)
    for big in big_files:
        owners = [i for i, bucket in enumerate(shards) if big in bucket]
        assert len(owners) == 1
    big_shards = {i for i, bucket in enumerate(shards) if any(b in bucket for b in big_files)}
    assert big_shards == {0, 1, 2, 3}


def test_select_shard_rejects_invalid_bounds(tmp_path: Path) -> None:
    """Out-of-range shard indices raise ValueError."""
    with pytest.raises(ValueError):
        select_shard(0, 4, root=tmp_path)
    with pytest.raises(ValueError):
        select_shard(5, 4, root=tmp_path)
    with pytest.raises(ValueError):
        partition_shards([], 0)


def test_repo_tests_partition_cleanly_into_four_nonempty_shards() -> None:
    """The real tests/ directory splits cleanly across 4 non-empty disjoint shards."""
    repo_tests = Path(__file__).resolve().parent
    all_files = discover_test_files(repo_tests)
    shards = [select_shard(i, 4, root=repo_tests) for i in range(1, 5)]
    assert all(len(bucket) > 0 for bucket in shards)
    flat = [p for bucket in shards for p in bucket]
    assert len(flat) == len(all_files)
    assert set(flat) == set(all_files)
