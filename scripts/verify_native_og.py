"""Verify and measure the native ObjectGraph parser binding against Python."""

from __future__ import annotations

import math
import statistics
import time
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Protocol


class NativeOGParser(Protocol):
    """Protocol for `hachi_native.parse_og_str`."""

    def __call__(self, raw_text: str, *, source_file: str = "") -> dict[str, Any]: ...


@dataclass(frozen=True)
class ParserBenchmark:
    """Median corpus parse timings across Python, native dict, and native OGFile."""

    corpus_files: int
    repetitions: int
    python_median_ms: float
    native_dict_median_ms: float
    native_model_median_ms: float

    @property
    def model_conversion_ms(self) -> float:
        """Return median Pydantic `OGFile.model_validate` overhead after native parsing."""
        return max(0.0, self.native_model_median_ms - self.native_dict_median_ms)


def installed_og_corpus() -> list[tuple[str, bytes]]:
    """Collect shipped `.og` files from the installed `hachi` package."""
    root = resources.files("hachi")
    entries: list[tuple[str, bytes]] = []

    def _walk(node: Any, prefix: str) -> None:
        if node.is_dir():
            children = sorted(node.iterdir(), key=lambda child: child.name)
            for child in children:
                rel = f"{prefix}/{child.name}" if prefix else child.name
                _walk(child, rel)
        elif node.name.endswith(".og"):
            entries.append((prefix, node.read_bytes()))

    for folder in ("default_skills", "packs"):
        candidate = root.joinpath(folder)
        if candidate.is_dir():
            _walk(candidate, folder)

    return entries


def _synthetic_valid_cases() -> list[tuple[str, bytes]]:
    deep_20 = "[" * 20 + "]" * 20
    return [
        (
            "crlf_and_cr.og",
            (
                b"::meta\r\n"
                b"  title: Line Endings\r\n"
                b"  min-agent-version: 0.3.0\r\n"
                b"\r"
                b"::index\r\n"
                b"  n1 | skill | all | 0.9 | alpha, beta\r\n"
                b"\r\n"
                b"::node[n1]\r"
                b"->[:role=skill]\r\n"
                b"->[:keywords=alpha, , beta]\r\n"
                b"::dense\r\n"
                b"first\rsecond\r\nthird\r\n"
                b"::end\r\n"
            ),
        ),
        (
            "unicode_and_blocks.og",
            (
                "::meta\n"
                "\u00a0\u3000title: 日本語 🚀 café\u0301\n"
                "  author: مرحبا\n"
                "::index\n"
                "  ノード1 | skill | all | NaN | 検索, 🚀\n"
                "  ノード2 | step | admin | 0.7_5 | a, , b\n"
                "::schema\n"
                "  node-types = skill|rule\n"
                "::changelog\n"
                "  2026-01-01 | added | node[ノード1] | 初期追加\n"
                "\n"
                "prefix\u2028::node[not_a_node]\n"
                "::node[ ノード1 ]\n"
                "->[:role=skill]\n"
                "->[:requires_auth=tok_α, tok_β]\n"
                "::assertions\n"
                "must pass\n"
                "::assertionfoo\n"
                "still assertion\n"
                "::schema-def\n"
                "ignored\n"
                "::steps\n"
                "1. ASCII step\n"
                "٢. Arabic-Indic step\n"
                "３. Fullwidth step\n"
                "::code[python]\n"
                "fallback text key\n"
                "::code[lang=rust]\n"
                "fn main() {}\n"
                "::api[ok]\n"
                "endpoint = https://example.com\n"
                f"schema = {deep_20}\n"
            ).encode(),
        ),
        (
            "malformed_non_fatal.og",
            b"garbage ::node[ unterminated\n::node[]\n::node[]]\n::dense\nok\n",
        ),
        (
            "node_limit_10000.og",
            "".join(f"::node[n{i}]\n" for i in range(10_000)).encode("utf-8"),
        ),
    ]


def _synthetic_failure_cases() -> list[tuple[str, bytes]]:
    deep_21 = "[" * 21 + "]" * 21
    return [
        (
            "missing_endpoint.og",
            b"::node[n]\n::api[a]\nmethod = POST\n",
        ),
        (
            "bad_schema_json.og",
            b"::node[n]\n::api[a]\nendpoint = https://example.com\nschema = {bad\n",
        ),
        (
            "bad_headers_json.og",
            b"::node[n]\n::api[a]\nendpoint = https://example.com\nheaders = {'a': 1}\n",
        ),
        (
            "schema_depth_21.og",
            (f"::node[n]\n::api[a]\nendpoint = https://example.com\nschema = {deep_21}\n").encode(),
        ),
        (
            "headers_depth_21.og",
            (
                f"::node[n]\n::api[a]\nendpoint = https://example.com\nheaders = {deep_21}\n"
            ).encode(),
        ),
        (
            "node_limit_10001.og",
            "".join(f"::node[n{i}]\n" for i in range(10_001)).encode("utf-8"),
        ),
    ]


def _assert_equal_payload(expected: Any, actual: Any, path: str) -> None:
    if isinstance(expected, float) and isinstance(actual, (int, float)):
        actual_f = float(actual)
        if math.isnan(expected):
            if not math.isnan(actual_f):
                raise RuntimeError(f"Mismatch at {path}: expected NaN, got {actual_f!r}.")
        elif expected != actual_f:
            raise RuntimeError(f"Mismatch at {path}: Python {expected!r} != native {actual_f!r}.")
        return
    if isinstance(expected, dict) and isinstance(actual, dict):
        if list(expected.keys()) != list(actual.keys()):
            raise RuntimeError(
                f"Key mismatch at {path}: {list(expected.keys())!r} != {list(actual.keys())!r}."
            )
        for key in expected:
            _assert_equal_payload(expected[key], actual[key], f"{path}.{key}")
        return
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            raise RuntimeError(f"Length mismatch at {path}: {len(expected)} != {len(actual)}.")
        for idx, (exp_item, act_item) in enumerate(zip(expected, actual, strict=True)):
            _assert_equal_payload(exp_item, act_item, f"{path}[{idx}]")
        return
    if expected != actual:
        raise RuntimeError(f"Mismatch at {path}: Python {expected!r} != native {actual!r}.")


def compare_og_parsers(
    parse_native: NativeOGParser,
    corpus: list[tuple[str, bytes]] | None = None,
) -> tuple[int, int]:
    """Compare Python `parse_og_file` against `hachi_native.parse_og_str`.

    File reads stay in Python; both structured output and `ValueError` failures
    are compared across shipped skills, edge syntax, and limits.

    Args:
        parse_native: The native parser callable (`hachi_native.parse_og_str`).
        corpus: Optional `(name, raw_bytes)` corpus; defaults to installed `.og` files.

    Returns:
        Tuple of `(valid_case_count, failure_case_count)` verified.

    Raises:
        RuntimeError: If Python and native disagree on output or failure behavior.
    """
    from hachi.og_engine.parser import OGFile, parse_og_file

    shipped = installed_og_corpus() if corpus is None else corpus
    if not shipped:
        raise RuntimeError("No shipped .og files were found in the installed hachi package.")

    valid_cases = [*shipped, *_synthetic_valid_cases()]
    failure_cases = _synthetic_failure_cases()

    with TemporaryDirectory(prefix="hachi-og-parity-") as temp_dir:
        root = Path(temp_dir)
        for idx, (label, raw_bytes) in enumerate(valid_cases):
            file_path = root / f"valid_{idx}.og"
            file_path.write_bytes(raw_bytes)
            expected = parse_og_file(str(file_path)).model_dump()
            actual_dict = parse_native(raw_bytes.decode("utf-8"), source_file=str(file_path))
            _assert_equal_payload(expected, actual_dict, label)
            actual_model = OGFile.model_validate(actual_dict).model_dump()
            _assert_equal_payload(expected, actual_model, f"{label}(model)")

        for idx, (label, raw_bytes) in enumerate(failure_cases):
            file_path = root / f"fail_{idx}.og"
            file_path.write_bytes(raw_bytes)
            py_failed = False
            try:
                parse_og_file(str(file_path))
            except ValueError:
                py_failed = True
            if not py_failed:
                raise RuntimeError(f"Python unexpectedly accepted invalid case {label}.")

            native_failed = False
            try:
                parse_native(raw_bytes.decode("utf-8"), source_file=str(file_path))
            except ValueError:
                native_failed = True
            if not native_failed:
                raise RuntimeError(f"Native parser unexpectedly accepted invalid case {label}.")

    return len(valid_cases), len(failure_cases)


def measure_og_parser_binding(
    parse_native: NativeOGParser,
    corpus: list[tuple[str, bytes]] | None = None,
    *,
    repetitions: int = 5,
) -> ParserBenchmark:
    """Measure Python vs native parser timings including binding and model conversion.

    All three paths include Python file reads so file I/O stays at the Python boundary.

    Args:
        parse_native: The native parser callable (`hachi_native.parse_og_str`).
        corpus: Optional `(name, raw_bytes)` corpus; defaults to installed `.og` files.
        repetitions: Number of timed passes over the full corpus (minimum 1).

    Returns:
        Median timings in milliseconds across the corpus.

    Raises:
        RuntimeError: If the corpus is empty or `repetitions < 1`.
    """
    from hachi.og_engine.parser import OGFile, parse_og_file

    if repetitions < 1:
        raise RuntimeError(f"repetitions must be at least 1, got {repetitions}.")
    shipped = installed_og_corpus() if corpus is None else corpus
    if not shipped:
        raise RuntimeError("No shipped .og files were found to benchmark.")

    with TemporaryDirectory(prefix="hachi-og-bench-") as temp_dir:
        root = Path(temp_dir)
        paths: list[Path] = []
        for idx, (_label, raw_bytes) in enumerate(shipped):
            file_path = root / f"skill_{idx}.og"
            file_path.write_bytes(raw_bytes)
            paths.append(file_path)

        # Warmup pass for each path.
        for path in paths:
            parse_og_file(str(path))
            text = path.read_text(encoding="utf-8")
            OGFile.model_validate(parse_native(text, source_file=str(path)))

        py_samples: list[float] = []
        dict_samples: list[float] = []
        model_samples: list[float] = []

        for _ in range(repetitions):
            t0 = time.perf_counter()
            for path in paths:
                parse_og_file(str(path))
            py_samples.append((time.perf_counter() - t0) * 1000.0)

            t1 = time.perf_counter()
            for path in paths:
                text = path.read_text(encoding="utf-8")
                parse_native(text, source_file=str(path))
            dict_samples.append((time.perf_counter() - t1) * 1000.0)

            t2 = time.perf_counter()
            for path in paths:
                text = path.read_text(encoding="utf-8")
                OGFile.model_validate(parse_native(text, source_file=str(path)))
            model_samples.append((time.perf_counter() - t2) * 1000.0)

    return ParserBenchmark(
        corpus_files=len(paths),
        repetitions=repetitions,
        python_median_ms=statistics.median(py_samples),
        native_dict_median_ms=statistics.median(dict_samples),
        native_model_median_ms=statistics.median(model_samples),
    )
