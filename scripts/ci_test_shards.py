"""Partition pytest test files into balanced, deterministic CI shards.

Uses longest-processing-time-first (LPT) bin packing by file byte size so large
integration test modules are spread evenly across GitHub Actions runners instead of
clustering on one shard. Every test file under ``tests/`` is assigned to exactly one
shard, with zero overlap and zero omissions.
"""

from __future__ import annotations

import argparse
from pathlib import Path

_DEFAULT_ROOT = Path("tests")
_IGNORED_DIRS = frozenset(
    {"__pycache__", ".git", ".pytest_cache", ".venv", "build", "dist", "node_modules"}
)
# Subtrees excluded by conftest.py pytest_ignore_collect during default `pytest` runs.
_EXCLUDED_SUBTREES: tuple[tuple[str, ...], ...] = (("e2e", "web_ui"),)


def discover_test_files(root: Path = _DEFAULT_ROOT) -> list[Path]:
    """Return every pytest test module under *root*, sorted by POSIX path.

    Matches pytest's default ``test_*.py`` and ``*_test.py`` filename conventions while
    skipping cache and environment directories.

    Args:
        root: Directory containing pytest test modules.

    Returns:
        Sorted list of matching test file paths relative to the current directory (or
        matching *root*'s form).
    """
    found: list[Path] = []
    for path in root.rglob("*.py"):
        if any(part in _IGNORED_DIRS for part in path.parts):
            continue
        rel_parts = path.relative_to(root).parts
        if any(rel_parts[: len(prefix)] == prefix for prefix in _EXCLUDED_SUBTREES):
            continue
        name = path.name
        if name.startswith("test_") or name.endswith("_test.py"):
            found.append(path)
    return sorted(found, key=lambda p: p.as_posix())


def partition_shards(files: list[Path], total_shards: int) -> list[list[Path]]:
    """Assign *files* to *total_shards* balanced buckets using LPT bin packing.

    Files are ordered largest-first (tie-broken by POSIX path) and assigned to the
    currently lightest bucket. Each resulting bucket is sorted by POSIX path for stable
    pytest collection order.

    Args:
        files: Test file paths to partition.
        total_shards: Number of shards (must be >= 1).

    Returns:
        List of *total_shards* lists whose disjoint union equals *files*.

    Raises:
        ValueError: If *total_shards* is less than 1.
    """
    if total_shards < 1:
        raise ValueError(f"total_shards must be >= 1, got {total_shards}")

    buckets: list[list[Path]] = [[] for _ in range(total_shards)]
    weights = [0] * total_shards

    sized = sorted(
        ((path.stat().st_size if path.exists() else 0, path) for path in files),
        key=lambda item: (-item[0], item[1].as_posix()),
    )
    for size, path in sized:
        lightest = min(range(total_shards), key=lambda idx: (weights[idx], idx))
        buckets[lightest].append(path)
        weights[lightest] += max(size, 1)

    return [sorted(bucket, key=lambda p: p.as_posix()) for bucket in buckets]


def select_shard(shard: int, total_shards: int, root: Path = _DEFAULT_ROOT) -> list[Path]:
    """Return the test files assigned to 1-based *shard* of *total_shards*.

    Args:
        shard: 1-based shard index (``1 <= shard <= total_shards``).
        total_shards: Total number of shards (>= 1).
        root: Directory to scan for pytest files.

    Returns:
        Sorted list of test file paths assigned to *shard*.

    Raises:
        ValueError: If *shard* or *total_shards* is out of range.
    """
    if total_shards < 1 or not (1 <= shard <= total_shards):
        raise ValueError(f"shard must satisfy 1 <= shard <= {total_shards}, got {shard}")
    files = discover_test_files(root)
    return partition_shards(files, total_shards)[shard - 1]


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint printing one relative POSIX test path per line."""
    parser = argparse.ArgumentParser(description="Emit test files for a CI shard.")
    parser.add_argument("--shard", type=int, required=True, help="1-based shard index.")
    parser.add_argument("--total", type=int, required=True, help="Total number of shards.")
    parser.add_argument(
        "--root",
        type=Path,
        default=_DEFAULT_ROOT,
        help="Root directory of pytest modules (default: tests).",
    )
    args = parser.parse_args(argv)
    for path in select_shard(args.shard, args.total, root=args.root):
        print(path.as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
