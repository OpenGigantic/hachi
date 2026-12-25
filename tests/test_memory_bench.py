"""Tests for the memory recall benchmark in benchmarks/memory_bench."""

from __future__ import annotations

from pathlib import Path

import pytest

from benchmarks.memory_bench.bench import (
    KINDS,
    Query,
    QueryResult,
    load_corpus,
    rank_of,
    report,
    run,
    score,
)


def test_corpus_is_well_formed() -> None:
    corpus = load_corpus()
    ids = [q.id for q in corpus.queries]
    assert len(ids) == len(set(ids))
    assert {q.kind for q in corpus.queries} == set(KINDS)
    for q in corpus.queries:
        assert q.expect, q.id
        assert all(f in corpus.facts for f in q.expect), q.id
    # The keyword backend stores the first 200 characters of a fact.
    assert all(len(text) < 200 for text in corpus.facts.values())
    assert len(set(corpus.facts.values())) == len(corpus.facts)


def test_rank_matches_a_result_that_contains_the_fact() -> None:
    facts = {"f1": "The user prefers dark mode.", "f2": "The cat is named Miso."}
    query = Query(id="q", kind="natural", text="cat name", expect=("f2",))
    results = [
        {"content": "[workspace_state] The user prefers dark mode."},
        {"content": "[workspace_state] [Recorded: today] The cat is  named Miso."},
    ]
    assert rank_of(results, query, facts) == 2
    assert rank_of(results[:1], query, facts) == 0


def test_score_counts_recall_and_reciprocal_rank() -> None:
    query = Query(id="q", kind="keyword", text="x", expect=("f",))
    results = [QueryResult(query, 1), QueryResult(query, 4), QueryResult(query, 0)]
    scores = score(results)
    assert scores["recall@1"] == 1 / 3
    assert scores["recall@5"] == 2 / 3
    assert scores["recall@10"] == 2 / 3
    assert scores["mrr"] == (1 + 1 / 4) / 3


def test_keyword_backend_runs_offline_on_the_corpus() -> None:
    """The fts5_only backend needs no model and no network, so CI can run it."""
    result = report(run("fts5_only"))
    assert set(result["by_kind"]) == set(KINDS)
    assert len(result["ranks"]) == len(load_corpus().queries)
    assert result["by_kind"]["keyword"]["recall@10"] > 0.5


def test_sqlite_backend_opts_into_its_explicit_model_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import benchmarks.memory_bench.bench as bench

    seen: dict[str, object] = {}

    class FakeEmbedder:
        def __init__(self, model_dir: Path, *, allow_download: bool = False) -> None:
            seen["model_dir"] = model_dir
            seen["allow_download"] = allow_download

    class FakeProvider:
        def __init__(self, *, embedder: object, recall_distance_max: float) -> None:
            seen["embedder"] = embedder
            seen["provider"] = self

    def fake_on_memory_files(
        provider: object, root: Path, corpus: object, backend: str
    ) -> object:
        return provider

    monkeypatch.setattr(bench, "MiniLMEmbedder", FakeEmbedder)
    monkeypatch.setattr(bench, "SqliteMemoryProvider", FakeProvider)
    monkeypatch.setattr(bench, "_on_memory_files", fake_on_memory_files)

    with bench.sqlite_backend(tmp_path, load_corpus()) as provider:
        assert provider is seen["provider"]

    assert seen["allow_download"] is True
    assert str(seen["model_dir"]).endswith("all-MiniLM-L6-v2")


def test_main_announces_the_sqlite_model_download(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import benchmarks.memory_bench.__main__ as cli

    monkeypatch.setattr(cli, "run", lambda _backend, corpus: run("fts5_only", corpus))

    assert cli.main(["sqlite"]) == 0

    assert "90 MB" in capsys.readouterr().err
