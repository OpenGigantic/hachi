"""Say how much of the evidence recall finds, and compare two runs question by question.

Every measure is one number per question, so two runs of the same questions can be
paired. Abstention questions have no evidence and are left out.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence

from benchmarks.longmemeval.dataset import Kind
from benchmarks.longmemeval.records import Found, QuestionRecord, RunRecord, System
from benchmarks.longmemeval.report import KIND_LABELS, format_changes, format_table
from benchmarks.longmemeval.scoring import Ranks, paired_difference

_LARGEST = 20


def measure_recall(record: QuestionRecord, name: str) -> dict[str, float]:
    """Return every recall measure of one question.

    Args:
        record: The question's results.
        name: A search in ``record.lists`` or a system in ``record.prompts``.

    Returns:
        For exchanges and for sessions: whether any evidence is in the top 1, 5, 10,
        and 20, the reciprocal rank of the first, whether all of it is in the top 20,
        and whether any or all of it is in the prompt. A measure the question has no
        labels or results for is missing.
    """
    measures: dict[str, float] = {}
    lists = record.lists.get(name, {})
    prompt = record.prompts.get(System(name)) if name in set(System) else None
    for level in ("exchange", "session"):
        ranks = {size: found for size, item in lists.items() if (found := _level(item, level))}
        if ranks:
            measures[f"{level} @1"] = float(ranks[min(ranks)].first == 1)
            for size, rank in sorted(ranks.items()):
                measures[f"{level} @{size}"] = float(rank.first > 0)
            last = ranks[_LARGEST]
            measures[f"{level} MRR"] = 1 / last.first if last.first else 0.0
            measures[f"all {level}s @{_LARGEST}"] = float(last.complete > 0)
        if prompt is not None and (shown := _level(prompt, level)):
            measures[f"{level} in prompt"] = float(shown.first > 0)
            measures[f"all {level}s in prompt"] = float(shown.complete > 0)
    return measures


def _level(found: Found, level: str) -> Ranks | None:
    return found.exchange if level == "exchange" else found.session


def report_recall(run: RunRecord) -> str:
    """Tabulate the mean of each recall measure, by search and kind of question."""
    answerable = [record for record in run.questions if record.kind is not Kind.ABSTENTION]
    names = list(dict.fromkeys(n for r in answerable for n in (*r.lists, *r.prompts)))
    return "\n\n".join(_recall_table(level, names, answerable) for level in ("exchange", "session"))


def _recall_table(level: str, names: Sequence[str], questions: Sequence[QuestionRecord]) -> str:
    keys = [key for n in names for record in questions for key in measure_recall(record, n)]
    columns = [key for key in dict.fromkeys(keys) if level in key]
    rows = []
    for name in names:
        for label, chosen in _groups(questions):
            measured = [measure_recall(record, name) for record in chosen]
            values = [[m[c] for m in measured if c in m] for c in columns]
            if not any(values):
                continue
            cells = [f"{statistics.fmean(v):.3f}" if v else "" for v in values]
            chars = [r.prompt_chars[System(name)] for r in chosen if name in r.prompt_chars]
            size = f"{statistics.fmean(chars):,.0f}" if chars else ""
            rows.append([name, label, str(max(map(len, values))), *cells, size])
    return format_table(["search", "kind", "questions", *columns, "prompt characters"], rows)


def _groups(questions: Sequence[QuestionRecord]) -> list[tuple[str, list[QuestionRecord]]]:
    groups = [("all", list(questions))]
    for kind, label in KIND_LABELS.items():
        if chosen := [record for record in questions if record.kind is kind]:
            groups.append((label, chosen))
    return groups


def report_recall_change(before: RunRecord, after: RunRecord, old: str, new: str) -> str:
    """Tabulate the paired difference in every recall measure that both runs have.

    Args:
        before: The first run.
        after: The second run, over the same questions.
        old: The search or system to read from the first run.
        new: The search or system to read from the second run.
    """
    first, second = _measures_by_name(before, old), _measures_by_name(after, new)
    changes = {
        measure: paired_difference(first[measure], second[measure])
        for measure in first
        if measure in second
    }
    return format_changes(f"{old} to {new}", changes)


def _measures_by_name(run: RunRecord, name: str) -> dict[str, dict[str, float]]:
    values: dict[str, dict[str, float]] = {}
    for record in run.questions:
        if record.kind is not Kind.ABSTENTION:
            for measure, value in measure_recall(record, name).items():
                values.setdefault(measure, {})[record.id] = value
    return values
