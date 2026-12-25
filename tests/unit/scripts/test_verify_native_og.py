"""Unit tests for the native ObjectGraph parser verification helpers."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from hachi.og_engine.parser import parse_og_file
from scripts.verify_native_og import (
    compare_og_parsers,
    installed_og_corpus,
    measure_og_parser_binding,
)


def _reference_native(raw_text: str, *, source_file: str = "") -> dict[str, Any]:
    with TemporaryDirectory(prefix="hachi-og-ref-") as temp_dir:
        path = Path(temp_dir) / "input.og"
        path.write_bytes(raw_text.encode("utf-8"))
        parsed = parse_og_file(str(path))
        parsed.source_file = source_file
        for node in parsed.nodes:
            node.source_file = source_file
        return parsed.model_dump()


def test_installed_og_corpus_finds_shipped_skills() -> None:
    """Discover shipped `.og` files from default skills and packs."""
    corpus = installed_og_corpus()
    assert len(corpus) >= 40
    assert all(name.endswith(".og") and data for name, data in corpus)


def test_compare_og_parsers_passes_for_matching_implementation() -> None:
    """Report valid and failure case counts when native output matches Python."""
    sample = [("mini.og", b"::meta\n  title: Mini\n::node[a]\n::dense\nhi\n")]
    valid_count, failure_count = compare_og_parsers(_reference_native, corpus=sample)
    assert valid_count == 5
    assert failure_count == 6


def test_compare_og_parsers_reports_structured_mismatch() -> None:
    """Fail loudly when the native parser diverges on any parsed field."""

    def _bad_native(raw_text: str, *, source_file: str = "") -> dict[str, Any]:
        payload = _reference_native(raw_text, source_file=source_file)
        payload["meta"]["title"] = "wrong"
        return payload

    sample = [("mini.og", b"::meta\n  title: Mini\n::node[a]\n::dense\nhi\n")]
    with pytest.raises(RuntimeError, match="mini.og.meta.title"):
        compare_og_parsers(_bad_native, corpus=sample)


def test_compare_og_parsers_reports_missed_failure() -> None:
    """Fail loudly when the native parser accepts an invalid `.og` case."""

    def _permissive_native(raw_text: str, *, source_file: str = "") -> dict[str, Any]:
        try:
            return _reference_native(raw_text, source_file=source_file)
        except ValueError:
            return _reference_native("", source_file=source_file)

    sample = [("mini.og", b"::meta\n  title: Mini\n::node[a]\n::dense\nhi\n")]
    with pytest.raises(RuntimeError, match="unexpectedly accepted invalid case"):
        compare_og_parsers(_permissive_native, corpus=sample)


def test_measure_og_parser_binding_returns_positive_timings() -> None:
    """Measure Python, native-dict, and native-model paths over a corpus."""
    sample = [
        ("one.og", b"::meta\n  title: One\n::node[a]\n::dense\nhi\n"),
        ("two.og", b"::meta\n  title: Two\n::node[b]\n::full\nbody\n"),
    ]
    bench = measure_og_parser_binding(_reference_native, corpus=sample, repetitions=2)
    assert bench.corpus_files == 2
    assert bench.repetitions == 2
    assert bench.python_median_ms >= 0.0
    assert bench.native_dict_median_ms >= 0.0
    assert bench.native_model_median_ms >= 0.0
    assert bench.model_conversion_ms >= 0.0
