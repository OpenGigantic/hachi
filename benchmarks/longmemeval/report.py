"""Turn a run's results into the tables people read."""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping, Sequence

from benchmarks.longmemeval.dataset import Kind
from benchmarks.longmemeval.records import IngestRecord, RunRecord, System
from benchmarks.longmemeval.scoring import (
    Change,
    mean_interval,
    paired_difference,
    repeat_spread,
)

KIND_LABELS = {
    Kind.SINGLE_USER: "user fact",
    Kind.SINGLE_ASSISTANT: "assistant fact",
    Kind.PREFERENCE: "preference",
    Kind.MULTI_SESSION: "multi-session",
    Kind.TEMPORAL: "dates",
    Kind.KNOWLEDGE_UPDATE: "update",
    Kind.ABSTENTION: "abstention",
}


def format_table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    """Write a Markdown table with the first column on the left."""
    lines = [header, [":--", *["--:"] * (len(header) - 1)], *rows]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def report_answers(run: RunRecord) -> str:
    """Tabulate accuracy by system and kind, with tokens and latency."""
    header = ["system", "all", "95% interval", *KIND_LABELS.values()]
    header += ["prompt tokens", "reply tokens", "seconds"]
    rows = []
    for system in run.settings.systems:
        interval = mean_interval(list(run.accuracy_by_question(system).values()))
        row = [system.value, f"{interval.value:.3f}", f"{interval.low:.2f} to {interval.high:.2f}"]
        row += [_kind_accuracy(run, system, kind) for kind in KIND_LABELS]
        records = [question.answers[system] for question in run.questions]
        row.append(f"{statistics.fmean(record.prompt_tokens for record in records):,.0f}")
        row.append(f"{statistics.fmean(record.output_tokens for record in records):,.0f}")
        row.append(f"{statistics.median(record.seconds for record in records):.1f}")
        rows.append(row)
    return format_table(header, rows)


def _kind_accuracy(run: RunRecord, system: System, kind: Kind) -> str:
    verdicts = [v for q in run.questions if q.kind is kind for v in q.answers[system].correct]
    return f"{statistics.fmean(verdicts):.2f}" if verdicts else ""


def report_ingest(run: RunRecord) -> str:
    """Tabulate what the write path stored and cost, by kind."""
    header = ["kind", "exchanges", "facts", "overwritten", "failed jobs", "evidence stored"]
    header += ["tokens in", "tokens out", "model s per exchange"]
    header += ["write ms per exchange", "search ms"]
    rows = []
    everything = [q.ingest for q in run.questions if q.ingest is not None]
    if not everything:
        return ""
    for kind, label in KIND_LABELS.items():
        records = [q.ingest for q in run.questions if q.kind is kind and q.ingest is not None]
        if records:
            rows.append(_ingest_row(label, records))
    rows.append(_ingest_row("all", everything))
    return format_table(header, rows)


def _ingest_row(label: str, records: Sequence[IngestRecord]) -> list[str]:
    exchanges = sum(record.exchanges for record in records)

    def mean(values: Iterable[float]) -> str:
        return f"{statistics.fmean(values):,.0f}"

    def share(values: Iterable[bool | None]) -> str:
        known = [value for value in values if value is not None]
        return f"{statistics.fmean(known):.2f} of {len(known)}" if known else ""

    return [
        label,
        mean(record.exchanges for record in records),
        mean(record.nodes for record in records),
        str(sum(record.overwritten for record in records)),
        str(sum(record.failed for record in records)),
        share(record.evidence_stored for record in records),
        mean(record.input_tokens for record in records),
        mean(record.output_tokens for record in records),
        f"{sum(record.model_seconds for record in records) / exchanges:.1f}",
        f"{1000 * sum(record.write_seconds for record in records) / exchanges:.0f}",
        f"{1000 * statistics.median(record.search_seconds for record in records):.1f}",
    ]


def report_noise(run: RunRecord) -> str:
    """Tabulate how much the repeats of one run disagree."""
    rows = []
    for system in run.settings.systems:
        runs = [
            {question.id: question.answers[system].correct[repeat] for question in run.questions}
            for repeat in range(run.settings.repeats)
        ]
        spread, flipped = repeat_spread(runs)
        accuracies = ", ".join(f"{statistics.fmean(r.values()):.3f}" for r in runs)
        rows.append([system.value, accuracies, f"{spread:.3f}", f"{flipped:.0%}"])
    header = ["system", "accuracy of each repeat", "standard deviation", "questions that flipped"]
    return format_table(header, rows)


def report_accuracy_change(before: RunRecord, after: RunRecord, old: System, new: System) -> str:
    """Tabulate the paired difference in accuracy between two runs or two systems, by kind.

    A question is won when most of its answers are right only in the second run, and lost
    when they are right only in the first.
    """
    first, second = before.accuracy_by_question(old), after.accuracy_by_question(new)
    kinds = {question.id: question.kind for question in before.questions}
    header = [f"{old} to {new}", "questions", "before", "after", "difference", "95% interval"]
    header += ["won", "lost", "verdict", "smallest gain it can show"]
    rows = []
    for label, kind in {"all": None, **{name: k for k, name in KIND_LABELS.items()}}.items():
        chosen = [q for q in first if kind is None or kinds[q] is kind]
        if not chosen:
            continue
        was = {q: first[q] for q in chosen}
        now = second if kind is None else {q: second[q] for q in chosen}
        change = paired_difference(was, now)
        won = sum(now[q] > 0.5 >= was[q] for q in chosen)
        lost = sum(was[q] > 0.5 >= now[q] for q in chosen)
        rows.append(
            [label, str(len(chosen)), f"{statistics.fmean(was.values()):.3f}"]
            + [f"{statistics.fmean(now.values()):.3f}", *_change_cells(change)[:2]]
            + [str(won), str(lost), *_change_cells(change)[2:]]
        )
    return format_table(header, rows)


def format_changes(title: str, changes: Mapping[str, Change]) -> str:
    """Write paired differences as a table; one is real when its interval leaves out 0."""
    header = [title, "difference", "95% interval", "verdict", "smallest gain it can show"]
    return format_table(header, [[name, *_change_cells(c)] for name, c in changes.items()])


def _change_cells(change: Change) -> list[str]:
    found = change.difference
    verdict = "real" if found.low > 0 or found.high < 0 else "within noise"
    interval = f"{found.low:+.3f} to {found.high:+.3f}"
    return [f"{found.value:+.3f}", interval, verdict, f"{change.smallest:.3f}"]
