"""Tests for finding evidence, choosing questions, the tables, and the judge check."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from benchmarks.longmemeval.agent_worker import set_clock
from benchmarks.longmemeval.dataset import Exchange, Kind, Question, Session
from benchmarks.longmemeval.ingest import IngestReport, StoredItem
from benchmarks.longmemeval.judge_check import SheetRow, report_agreement, write_sheet
from benchmarks.longmemeval.recall import measure_recall, report_recall, report_recall_change
from benchmarks.longmemeval.recall_worker import memory_text
from benchmarks.longmemeval.records import (
    AnswerRecord,
    QuestionRecord,
    RunRecord,
    Settings,
    System,
)
from benchmarks.longmemeval.report import (
    report_accuracy_change,
    report_answers,
    report_noise,
)
from benchmarks.longmemeval.runner import (
    locate,
    locate_in_prompt,
    locate_messages,
    pick_opening,
    pick_questions,
    worker_environment,
)
from benchmarks.longmemeval.scoring import Ranks, Source

_DAY = datetime(2023, 5, 1)  # noqa: DTZ001 (the dataset has no time zone)


def _question(question_id: str = "q", kind: Kind = Kind.SINGLE_USER) -> Question:
    return Question(
        id=question_id,
        kind=kind,
        judge_type=Kind.SINGLE_USER,
        text="What is my cat called?",
        date=_DAY,
        answer="Miso",
        evidence_sessions=frozenset({"cats"}),
        sessions=(
            Session("birds", _DAY, (Exchange("", "Hi."), Exchange("Which bird is that?", "?"))),
            Session(
                "cats", _DAY, (Exchange("Hi", "Hi"), Exchange("Miso!", "Ok", is_evidence=True))
            ),
        ),
    )


def _run(verdicts: dict[str, list[bool]], *, with_texts: bool = True) -> RunRecord:
    """A run where ``hachi`` got the given verdicts and ``none`` was always wrong."""
    questions = []
    for question_id, correct in verdicts.items():
        wrong = [False] * len(correct)
        questions.append(
            QuestionRecord(
                id=question_id,
                kind=Kind.SINGLE_USER,
                answers={
                    system: AnswerRecord(
                        correct=grades,
                        prompt_tokens=100,
                        output_tokens=10,
                        seconds=1.5,
                        texts=[f"{system} says"] * len(correct) if with_texts else [],
                    )
                    for system, grades in ((System.HACHI, correct), (System.NONE, wrong))
                },
            )
        )
    repeats = len(next(iter(verdicts.values())))
    settings = Settings(systems=[System.HACHI, System.NONE], repeats=repeats)
    return RunRecord(settings=settings, code="abc", model="fake", questions=questions)


def test_evidence_is_located_by_session_and_by_exchange() -> None:
    record = locate([Source("cats", 0), None, Source("cats", 1)], _question())

    assert record.session == Ranks(first=1, complete=1)
    assert record.exchange == Ranks(first=3, complete=3)
    assert locate([Source("cats")], _question(), by_exchange=False).exchange is None


def test_evidence_counts_as_shown_when_its_fact_or_its_message_is_in_the_prompt() -> None:
    items = {
        "a": StoredItem(text="The cat is called Miso.", session="cats", exchange=1),
        "b": StoredItem(text="Episode: birds and more", session="birds", exchange=None),
    }
    report = IngestReport(
        items=items,
        overwritten=0,
        statuses={},
        exchanges=4,
        model_seconds=0,
        write_seconds=0,
        input_tokens=0,
        output_tokens=0,
    )

    whole = locate_in_prompt(
        "- Episode: birds and more\n- The cat is called Miso.", report, _question()
    )
    cut = locate_in_prompt("- Episode: birds and more\n- The cat is", report, _question())
    quoted = locate_in_prompt("- (2023-05-01) User: Miso!", report, _question())

    assert whole.exchange is not None
    assert whole.exchange.first
    assert whole.session.complete
    assert cut.exchange == Ranks(first=0, complete=0)
    assert cut.session == Ranks(first=0, complete=0)
    assert quoted.exchange == Ranks(first=1, complete=1)


def _recall_run(ranks: list[int], kind: Kind = Kind.SINGLE_USER) -> RunRecord:
    """A recall run where each question's one evidence exchange has the given rank, or 0."""
    questions = []
    for number, rank in enumerate(ranks):
        items = [Source("birds", 0)] * 20
        if rank:
            items[rank - 1] = Source("cats", 1)
        questions.append(
            QuestionRecord(
                id=f"q{number}",
                kind=kind,
                lists={"hachi": {size: locate(items[:size], _question()) for size in (5, 10, 20)}},
                prompts={System.HACHI: locate(items[:5], _question())},
                prompt_chars={System.HACHI: 1000},
            )
        )
    settings = Settings(systems=[System.HACHI], repeats=0)
    return RunRecord(settings=settings, code="abc", model="fake", questions=questions)


def test_recall_is_measured_at_each_size_and_in_the_prompt() -> None:
    first, eighth, missing = _recall_run([1, 8, 0]).questions

    assert measure_recall(first, "hachi")["exchange @1"] == 1
    assert measure_recall(eighth, "hachi") == {
        "exchange @1": 0,
        "exchange @5": 0,
        "exchange @10": 1,
        "exchange @20": 1,
        "exchange MRR": 1 / 8,
        "all exchanges @20": 1,
        "exchange in prompt": 0,
        "all exchanges in prompt": 0,
        "session @1": 0,
        "session @5": 0,
        "session @10": 1,
        "session @20": 1,
        "session MRR": 1 / 8,
        "all sessions @20": 1,
        "session in prompt": 0,
        "all sessions in prompt": 0,
    }
    assert set(measure_recall(missing, "hachi").values()) == {0}
    assert measure_recall(first, "plain") == {}


def test_the_recall_table_averages_the_questions_with_evidence() -> None:
    table = report_recall(_recall_run([1, 8, 0, 3]))

    assert "| hachi | all | 4 | 0.250 | 0.500 | 0.750 | 0.750 | 0.365 | 0.750 |" in table
    assert "| hachi |" not in report_recall(_recall_run([1], Kind.ABSTENTION))


def test_a_recall_change_is_paired_by_question() -> None:
    before = _recall_run([8] * 10 + [2] * 30)
    after = _recall_run([2] * 40)

    table = report_recall_change(before, after, "hachi", "hachi")

    assert "| exchange @5 | +0.250 |" in table
    assert "| real |" in table
    assert "| exchange @20 | +0.000 | +0.000 to +0.000 | within noise |" in table


def test_the_opening_message_is_about_something_else() -> None:
    assert pick_opening(_question()) == "Which bird is that?"


def test_a_limit_takes_the_first_questions_of_each_kind() -> None:
    questions = [_question("a"), _question("b"), _question("c", Kind.TEMPORAL)]

    picked = pick_questions(questions, ["b", "c", "a"], limit=1)

    assert [question.id for question in picked] == ["b", "c"]
    assert len(pick_questions(questions, ["b", "c", "a"], limit=0)) == 3


def test_a_worker_gets_no_keys_that_hachi_would_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    monkeypatch.setenv("OPENAI_API_KEY", "other")

    env = worker_environment(tmp_path)

    assert not [name for name in env if name.endswith("_API_KEY")]
    assert env["XDG_DATA_HOME"] == str(tmp_path / "data")
    assert env["HOME"] == str(tmp_path / "user")


def test_only_the_part_of_the_prompt_from_memory_is_kept() -> None:
    prompt = ("BASE\n\nprofile: cat\n", "clock\n\n--- RECALLED CONTEXT ---\n- the cat is Miso\n")

    assert memory_text(prompt, "BASE") == "profile: cat\n\n- the cat is Miso"
    assert memory_text(("BASE", "clock"), "BASE") == ""
    with pytest.raises(RuntimeError, match="base prompt"):
        memory_text(prompt, "OTHER")


def test_the_clock_shows_the_question_date() -> None:
    prompt = "--- TIME ---\nThe current local time is: Friday, 2030-01-04 10:00:00\nNext line"

    changed = set_clock(prompt, datetime(2023, 5, 30, 23, 40))  # noqa: DTZ001

    assert "Tuesday, 2023-05-30 23:40:00\nNext line" in changed
    assert "2030" not in changed
    with pytest.raises(RuntimeError, match="found 0"):
        set_clock("no clock", _DAY)


def test_tables_show_accuracy_and_noise() -> None:
    run = _run({"a": [True, True], "b": [True, False], "c": [False, False], "d": [True, True]})

    assert "| hachi | 0.625 |" in report_answers(run)
    assert "| none | 0.000 |" in report_answers(run)
    assert "| hachi | 0.750, 0.500 | 0.177 | 25% |" in report_noise(run)


def test_a_difference_says_whether_it_is_more_than_noise() -> None:
    run = _run({f"q{n}": [n % 2 == 0] for n in range(30)})

    better = report_accuracy_change(run, run, System.NONE, System.HACHI)
    same = report_accuracy_change(run, run, System.HACHI, System.HACHI)

    assert "| all | 30 | 0.000 | 0.500 | +0.500 |" in better
    assert "| 15 | 0 | real |" in better
    assert "| real |" in better
    assert "within noise" in same


def test_a_change_is_shown_for_each_kind_with_the_questions_won_and_lost() -> None:
    before = _run({"a": [True, True, False], "b": [False, False, True], "c": [True] * 3})
    after = _run({"a": [False, False, True], "b": [True, True, False], "c": [True] * 3})
    for run in (before, after):
        run.questions[2].kind = Kind.TEMPORAL

    lines = report_accuracy_change(before, after, System.HACHI, System.HACHI).splitlines()

    cells = {row[0]: row for row in ([c.strip() for c in r.split("|")[1:-1]] for r in lines[2:])}
    assert {label: row[1] for label, row in cells.items()} == {
        "all": "3",
        "user fact": "2",
        "dates": "1",
    }
    assert cells["all"][6:8] == ["1", "1"]
    assert cells["dates"][6:8] == ["0", "0"]


def test_runs_of_different_questions_are_not_compared() -> None:
    with pytest.raises(ValueError, match="different questions"):
        report_accuracy_change(
            _run({"a": [True]}), _run({"a": [True], "b": [True]}), System.HACHI, System.HACHI
        )


def test_a_quoted_message_counts_as_shown_even_when_it_is_cut() -> None:
    long = " ".join(f"word{n}" for n in range(60))
    question = Question(
        id="q",
        kind=Kind.SINGLE_USER,
        judge_type=Kind.SINGLE_USER,
        text="?",
        date=_DAY,
        answer="",
        evidence_sessions=frozenset({"s"}),
        sessions=(
            Session("s", _DAY, (Exchange("Hi", "Hello"), Exchange(long, "Ok", is_evidence=True))),
        ),
    )

    cut = locate_messages(f"- (2023-05-01) User: ...{long[100:260]}...", question)
    absent = locate_messages("- (2023-05-01) User: something else", question)

    assert cut.exchange == Ranks(first=1, complete=1)
    assert absent.exchange == Ranks(first=0, complete=0)


def test_the_sheet_hides_the_verdict_and_the_check_counts_disagreements(tmp_path: Path) -> None:
    run = _run({f"q{n}": [n < 4] for n in range(8)})
    questions = [_question(f"q{n}") for n in range(8)]
    path = tmp_path / "sheet.jsonl"

    write_sheet(run, questions, path, count=6, seed=1)

    rows = [SheetRow.model_validate_json(line) for line in path.read_text("utf-8").splitlines()]
    accepted = [r for r in rows if r.system is System.HACHI and int(r.question_id[1:]) < 4]
    assert len(rows) == 6
    assert len(accepted) == 3
    assert all(row.correct is None for row in rows)
    with pytest.raises(ValueError, match="6 rows have no grade"):
        report_agreement(run, path)

    # Agree with everything except one answer the judge accepted.
    lines = []
    for row in rows:
        right = row in accepted and row is not accepted[0]
        lines.append(row.model_copy(update={"correct": right}).model_dump_json())
    path.write_text("\n".join(lines), encoding="utf-8")

    report = report_agreement(run, path)
    assert "6 answers graded, 5 agree (83%), kappa 0.67" in report
    assert "judge too lenient: 1, judge too strict: 0" in report
    assert accepted[0].question_id in report
