# Product baseline

| | |
|:--|:--|
| Captured | 2026-12-23, Hachi 0.4.0 at `f124e04b` |
| Machine | macOS 27.3 arm64, Python 3.12.14, uv 0.12.13 |
| Machine-readable data | `benchmarks/PRODUCT_BASELINE.json` |

This page records the Phase 0 baseline for the product roadmap.
The JSON file holds the same measurements for scripts and later comparisons.

## Measured baseline

| Metric | Baseline | Command or method |
|:--|:--|:--|
| Clean-home CLI startup | `--version` 0.358s median, `config` 0.350s, `models` 0.351s, `doctor --json` 0.348s, `memory search` 0.387s | Three cold trials per command in a fresh temporary home with no provider keys |
| First task on a local stub model | 0.419s median, 0.432s max over five runs | `hachi run --once "Say hello"` against a local OpenAI-compatible stub |
| First-token latency | Not measured live | Needs a live provider key and a warm session |
| Turn cost | 5,673 offline prompt tokens: 3,146 system, 2,519 tools, 8 user, with 18 core tools | `uv run python scripts/measure_turn.py` offline mode |
| Eval regression suite | 14 passed, 0 failed in 0.39s | `uv run hachi eval run` |
| `.og` skill benchmark | 75 nodes, 247 routed tokens against 16,979 dump-all tokens (98.55% savings), P@1 0.871, P@5 1.000, MRR 0.9355, negative FPR 0.200, gate passed | `uv run hachi skill benchmark --suite fast --dir src/hachi/default_skills --json` |
| Memory benchmark | `sqlite`: R@1 0.911, R@10 1.000, MRR 0.932, paraphrase R@1 0.733. `fts5_only`: R@1 0.711, R@10 0.822, MRR 0.742 | `uv run python -m benchmarks.memory_bench --output benchmarks/memory_bench/results.json` |
| Local full gate | 17 passed, 0 failed, 0 skipped in 186.37s, with 3 advisory failures | `uv run python scripts/preflight.py` |
| Python test suite | 5,547 passed, 0 failed, 35 skipped in 119.03s | `uv run pytest -q` |

The local gate and suite runs ignored a pre-existing untracked test file that was present in the working tree.
That file is not part of the repository at this commit.
The memory benchmark's first run took 21.43s and downloaded the 90 MB embedding model into the temporary home.

## Target review

| Target | Baseline evidence | Decision |
|:--|:--|:--|
| Install to first useful task under 5 minutes | 0.419s local stub first task; the live provider flow is not measured | Keep target and measure the live flow on three operating systems in Phase 1. |
| Warm p95 first-token latency under 2 seconds | Not measured live; the local stub full-turn median is 0.419s | Keep target and calibrate with a live provider. |
| At least 30 deterministic eval cases in Phase 1 | 14 cases | Keep target. |
| No regression from 0.91 memory recall at 1 | `sqlite` measures 0.911 | Keep target. |
| At least 0.80 memory paraphrase recall at 1 by Phase 3 | `sqlite` measures 0.733 | Keep target. |
| Maintain the 80% skill token savings gate | 98.55% savings on 75 nodes, with negative-probe FPR 0.200 | Keep gate and investigate the negative-probe false positive. |
| Keep pull request feedback fast | 186.37s for the local full gate | Track local and CI durations per release. |
| No test regression | 5,547 passed, 35 skipped | Use as the Phase 1 regression reference. |

## Open baseline gaps

Live provider first-token latency and live turn cost need a configured provider key.
Record them on each supported provider before the Phase 1 exit gate.
Receipt coverage and duplicate or unapproved side-effect rates cannot be measured until receipts exist in WP-10.
CI duration and flake rate need a week of runs before WP-06 can set targets.
The three-OS first-run smoke test in `tests/e2e/test_first_run.py` was added in #848 and covers the clean-home path on Ubuntu, macOS, and Windows.
