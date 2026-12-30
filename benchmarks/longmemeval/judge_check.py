"""Check the judge against a person: write a blind sheet, then compare the grades."""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from benchmarks.longmemeval.dataset import Kind, Question
from benchmarks.longmemeval.records import RunRecord, System


class SheetRow(BaseModel):
    """One answer to grade by hand. The judge's verdict isn't on the sheet.

    Attributes:
        question_id: The question.
        system: The system that answered.
        kind: What the question tests.
        question: The question's text.
        reference: The reference answer, or the rubric.
        answer: The answer to grade.
        correct: Your grade: fill in true or false.
        note: Why, when it isn't obvious.
    """

    question_id: str
    system: System
    kind: Kind
    question: str
    reference: str
    answer: str
    correct: bool | None = None
    note: str = ""


def write_sheet(
    run: RunRecord, questions: Sequence[Question], path: Path, *, count: int, seed: int
) -> None:
    """Write answers to grade, half of them accepted by the judge and half rejected.

    Mistakes in both directions show up this way even when most answers are right.
    The sheet is shuffled and doesn't say which half an answer is from.

    Args:
        run: A development run; a held-out run keeps no answers.
        questions: The dataset's questions.
        path: Where to write the sheet, one JSON object per line.
        count: How many answers to write.
        seed: Which answers to pick.
    """
    rng = random.Random(seed)  # noqa: S311 (picks rows, not a secret)
    by_id = {question.id: question for question in questions}
    accepted: list[SheetRow] = []
    rejected: list[SheetRow] = []
    for record in run.questions:
        question = by_id[record.id]
        for system, answers in record.answers.items():
            row = SheetRow(
                question_id=record.id,
                system=system,
                kind=record.kind,
                question=question.text,
                reference=question.answer,
                answer=answers.texts[0],
            )
            (accepted if answers.correct[0] else rejected).append(row)
    half = count // 2
    rows = rng.sample(accepted, min(half, len(accepted)))
    rows += rng.sample(rejected, min(count - half, len(rejected)))
    rng.shuffle(rows)
    path.write_text("".join(row.model_dump_json() + "\n" for row in rows), encoding="utf-8")


def report_agreement(run: RunRecord, path: Path) -> str:
    """Compare the judge's verdicts with the grades on a sheet.

    Args:
        run: The run the sheet was written from.
        path: The sheet, with every ``correct`` filled in.

    Returns:
        The counts, the disagreements, and Cohen's kappa.

    Raises:
        ValueError: When a row has no grade.
    """
    judged = {
        (record.id, system): answers.correct[0]
        for record in run.questions
        for system, answers in record.answers.items()
    }
    rows = [SheetRow.model_validate_json(line) for line in path.read_text("utf-8").splitlines()]
    if ungraded := sum(1 for row in rows if row.correct is None):
        raise ValueError(f"{ungraded} rows have no grade")
    pairs = Counter((judged[row.question_id, row.system], bool(row.correct)) for row in rows)
    agreed = pairs[True, True] + pairs[False, False]
    lines = [
        f"{len(rows)} answers graded, {agreed} agree ({agreed / len(rows):.0%}),"
        f" kappa {_kappa(pairs):.2f}",
        f"judge too lenient: {pairs[True, False]}, judge too strict: {pairs[False, True]}",
    ]
    for row in rows:
        verdict = judged[row.question_id, row.system]
        if verdict != row.correct:
            lines.append(
                f"- {row.question_id} {row.system} ({row.kind}): judge {verdict},"
                f" by hand {row.correct}. {row.note}"
            )
    return "\n".join(lines)


def _kappa(pairs: Counter[tuple[bool, bool]]) -> float:
    total = sum(pairs.values())
    observed = (pairs[True, True] + pairs[False, False]) / total
    judge_yes = (pairs[True, True] + pairs[True, False]) / total
    hand_yes = (pairs[True, True] + pairs[False, True]) / total
    expected = judge_yes * hand_yes + (1 - judge_yes) * (1 - hand_yes)
    return 1.0 if expected == 1 else (observed - expected) / (1 - expected)
