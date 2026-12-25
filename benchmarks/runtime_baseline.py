"""Measure Hachi's offline CLI startup, scripted turns, and ObjectGraph parsing."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

_SCRIPT = Path(__file__).resolve()
_ROOT = _SCRIPT.parent.parent
_CORPUS = ("src/hachi/default_skills", "src/hachi/packs")
_MODES = ("no_tool", "one_tool", "og_parse")
_MIB = 1024**2


@dataclass(frozen=True, slots=True)
class Samples:
    """Elapsed times and child process peak resident memory."""

    wall_ms: tuple[float, ...]
    peak_rss_mib: tuple[float, ...]


def _git(*args: str) -> str:
    return subprocess.check_output(("git", *args), cwd=_ROOT, text=True, encoding="utf-8")


def _og_paths() -> list[str]:
    return sorted(
        name for name in _git("ls-files", "-z", "--", *_CORPUS).split("\0") if name.endswith(".og")
    )


def _turn_samples(count: int, warmups: int, *, with_tool: bool) -> list[float]:
    from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
    from hachi.core.eval import ScriptedLLMClient
    from hachi.core.llm import LLMResponse, ToolCall

    registry = ToolRegistry()
    responses = [LLMResponse(content="pong")]
    if with_tool:
        registry.register(
            {
                "name": "echo",
                "description": "Echo a value",
                "input_schema": {
                    "type": "object",
                    "properties": {"value": {"type": "string"}},
                    "required": ["value"],
                },
            },
            lambda value: value,
        )
        responses.insert(
            0,
            LLMResponse(tool_calls=[ToolCall(id="echo-1", name="echo", input={"value": "sample"})]),
        )
    client = ScriptedLLMClient(responses)
    memory = SubAgentMemory()
    loop = ExecutionLoop(client, registry, memory, base_system_prompt="eval-replay")
    elapsed = []
    try:
        for _ in range(warmups + count):
            memory.history.clear()
            client.calls = 0
            started = time.perf_counter_ns()
            loop.add_user_message("Reply with pong.")
            reply = loop.run(max_iterations=10)
            elapsed.append((time.perf_counter_ns() - started) / 1e6)
            if reply != "pong" or client.calls != len(responses):
                raise RuntimeError("Scripted turn did not finish as expected")
            if with_tool and memory.history[-2].content != [
                {"type": "tool_result", "tool_use_id": "echo-1", "content": "sample"}
            ]:
                raise RuntimeError("Echo turn did not return the expected tool result")
    finally:
        loop.shutdown()
    return elapsed[warmups:]


def _parse_samples(count: int, warmups: int) -> list[float]:
    from hachi.og_engine.parser import parse_og_file

    paths = [str(_ROOT / name) for name in _og_paths()]
    elapsed = []
    for _ in range(warmups + count):
        started = time.perf_counter_ns()
        graphs = [parse_og_file(path) for path in paths]
        elapsed.append((time.perf_counter_ns() - started) / 1e6)
        if not any(graph.nodes for graph in graphs):
            raise RuntimeError("The shipped ObjectGraph corpus contains no parsed nodes")
        del graphs
    return elapsed[warmups:]


def _timed_process(*argv: str) -> tuple[str, float, float]:
    with tempfile.TemporaryDirectory(prefix="hachi-runtime-baseline-") as folder:
        home = str(Path(folder).resolve())
        sandbox = (
            "(version 1) (allow default) (deny network*) (deny file-write*)"
            f" (allow file-write* (subpath {json.dumps(home, ensure_ascii=False)})"
            ' (literal "/dev/null"))'
        )
        env = {
            "PATH": os.defpath,
            "HOME": home,
            "TMPDIR": home,
            "HACHI_DISABLE_DOTENV_AUTOLOAD": "1",
            "PYTHONHASHSEED": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(_ROOT / "src"),
        }
        started = time.perf_counter_ns()
        process = subprocess.run(
            ("/usr/bin/sandbox-exec", "-p", sandbox, "/usr/bin/time", "-l", *argv),
            cwd=home,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        wall_ms = (time.perf_counter_ns() - started) / 1e6
    if process.returncode:
        raise RuntimeError(f"{argv[0]} exited {process.returncode}: {process.stderr.strip()}")
    rss = re.search(r"^\s*(\d+)\s+maximum resident set size\s*$", process.stderr, re.MULTILINE)
    if rss is None:
        raise RuntimeError("macOS time did not report peak RSS")
    return process.stdout, wall_ms, int(rss[1]) / _MIB


def _cold_cli(count: int) -> Samples:
    launcher = Path(sysconfig.get_path("scripts"), "hachi")
    elapsed, peaks = [], []
    for _ in range(count):
        out, wall, peak = _timed_process(str(launcher), "--version")
        if not re.fullmatch(r"hachi \S+", out.strip()):
            raise RuntimeError(f"Unexpected version output: {out!r}")
        elapsed.append(wall)
        peaks.append(peak)
    return Samples(tuple(elapsed), tuple(peaks))


def _warm_samples(mode: str, workers: int, count: int, warmups: int) -> Samples:
    elapsed, peaks = [], []
    for _ in range(workers):
        out, _, peak = _timed_process(
            sys.executable,
            str(_SCRIPT),
            "--worker",
            mode,
            "--samples",
            str(count),
            "--warmups",
            str(warmups),
        )
        batch = json.loads(out)
        if len(batch) != count:
            raise RuntimeError(f"Unexpected sample count for {mode}")
        elapsed.extend(batch)
        peaks.append(peak)
    return Samples(tuple(elapsed), tuple(peaks))


def _distribution(samples: tuple[float, ...]) -> dict[str, object]:
    ordered = sorted(samples)
    return {
        "n": len(samples),
        "median": statistics.median(samples),
        "p05": ordered[math.ceil(0.05 * len(samples)) - 1],
        "p95": ordered[math.ceil(0.95 * len(samples)) - 1],
        "samples": samples,
    }


def _summarize(samples: Samples) -> dict[str, object]:
    return {
        "wall_ms": _distribution(samples.wall_ms),
        "peak_rss_mib": _distribution(samples.peak_rss_mib),
    }


def _report(workers: int, *, quick: bool) -> dict[str, object]:
    revision = _git("rev-parse", "HEAD").strip()
    if _git("status", "--porcelain"):
        raise RuntimeError("Run the baseline from a clean checkout")
    paths = _og_paths()
    results = {
        "cold_cli": _cold_cli(1 if quick else 25),
        "no_tool": _warm_samples("no_tool", workers, 2 if quick else 50, 1 if quick else 10),
        "one_tool": _warm_samples("one_tool", workers, 2 if quick else 50, 1 if quick else 10),
        "og_parse": _warm_samples("og_parse", workers, 2 if quick else 12, 1 if quick else 3),
    }
    if _git("rev-parse", "HEAD").strip() != revision or _git("status", "--porcelain"):
        raise RuntimeError("The measured checkout changed during the benchmark")
    return {
        "schema_version": 1,
        "revision": revision,
        "platform": platform.platform(),
        "processor": subprocess.check_output(
            ("/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"), text=True
        ).strip(),
        "python": platform.python_version(),
        "quick": quick,
        "corpus_file_count": len(paths),
        "corpus_bytes": sum((_ROOT / name).stat().st_size for name in paths),
        "parse_files_per_second": _distribution(
            tuple(len(paths) * 1000 / ms for ms in results["og_parse"].wall_ms)
        ),
        "workloads": {mode: _summarize(samples) for mode, samples in results.items()},
    }


def main(argv: list[str] | None = None) -> int:
    """Write offline runtime measurements as JSON to stdout."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--quick", action="store_true", help="Run a smoke check with fewer samples."
    )
    parser.add_argument("--worker", choices=_MODES, help=argparse.SUPPRESS)
    parser.add_argument("--samples", type=int, default=2, help=argparse.SUPPRESS)
    parser.add_argument("--warmups", type=int, default=1, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.samples < 1 or args.warmups < 0:
        parser.error("Sample count must be positive and warmup count cannot be negative.")
    if args.worker == "og_parse":
        result: object = _parse_samples(args.samples, args.warmups)
    elif args.worker:
        result = _turn_samples(args.samples, args.warmups, with_tool=args.worker == "one_tool")
    else:
        if sys.platform != "darwin":
            parser.error("The baseline runner requires macOS sandbox-exec and time -l.")
        result = _report(1 if args.quick else 7, quick=args.quick)
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
