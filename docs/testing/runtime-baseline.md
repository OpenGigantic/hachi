# Python runtime baseline

Measure the local Python paths before comparing a native backend.
Use a clean checkout and run on macOS, where the runner uses `sandbox-exec` to block network access and `time -l` to measure peak resident memory.
Each child starts in a temporary home without inherited credentials or dotenv loading.

```bash
uv sync --extra dev
uv run --no-sync python benchmarks/runtime_baseline.py --quick
uv run --no-sync python benchmarks/runtime_baseline.py > /tmp/hachi-runtime-baseline.json
```

Keep the JSON with your comparison.
It records the Git revision, host, Python version, raw timings, sample counts, median, and nearest-rank percentiles.
Run both versions on the same host with the same Python environment, and avoid competing work on that machine.
The quick run checks that all workloads complete, not how fast they are.

| Workload | What it measures | Samples |
| --- | --- | --- |
| Cold CLI | A fresh `hachi --version` subprocess, including the launcher and measurement wrappers | 25 launches |
| Warm turn without tools | A fixed prompt and a canned model reply through `ExecutionLoop` | 50 turns in each of 7 processes, after 10 warmups each |
| Warm turn with one tool | A scripted response requests a local echo, then the model returns a final reply | 50 turns in each of 7 processes, after 10 warmups each |
| Warm ObjectGraph corpus | One pass through the tracked `.og` files in `default_skills` and `packs`, including warm file reads and parsed object construction | 12 passes in each of 7 processes, after 3 warmups each |

Peak RSS is a high-water mark over one child process, including imports and warmups.
CLI timing does not measure readiness or flush the OS file cache.
Scripted turns omit provider calls, session boot, persistence, and external tool latency.
The parser pass excludes skill indexing and search.
These measurements describe local workloads, not end-to-end response latency or a speedup from Rust.
