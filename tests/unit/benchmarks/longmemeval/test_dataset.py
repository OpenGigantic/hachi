"""Tests for reading, shrinking, and sampling the LongMemEval dataset."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from benchmarks.longmemeval.dataset import (
    SPLIT_FILE,
    Exchange,
    Kind,
    Question,
    Session,
    draw_sample,
    format_date,
    parse_questions,
    read_sample,
    shrink_history,
    write_sample,
)


def _raw_question(**changes: object) -> dict[str, object]:
    return {
        "question_id": "q1",
        "question_type": "single-session-user",
        "question": "What is my cat called?",
        "question_date": "2023/05/30 (Tue) 23:40",
        "answer": "Miso",
        "answer_session_ids": ["late"],
        "haystack_dates": ["2023/05/20 (Sat) 02:21", "2023/05/01 (Mon) 10:00"],
        "haystack_session_ids": ["late", "early"],
        "haystack_sessions": [
            [
                {"role": "user", "content": "My cat is Miso.", "has_answer": True},
                {"role": "assistant", "content": "Lovely name."},
            ],
            [{"role": "user", "content": "Hi."}, {"role": "assistant", "content": "Hello."}],
        ],
        **changes,
    }


def _parse_one(**changes: object) -> Question:
    return parse_questions(json.dumps([_raw_question(**changes)]))[0]


def _question_of(session_count: int, evidence: set[str]) -> Question:
    day = datetime(2023, 5, 1)  # noqa: DTZ001 (the dataset has no time zone)
    sessions = tuple(
        Session(f"s{n}", day.replace(day=n + 1), (Exchange("hi", "hello"),))
        for n in range(session_count)
    )
    return Question(
        id="q",
        kind=Kind.MULTI_SESSION,
        judge_type=Kind.MULTI_SESSION,
        text="?",
        date=day,
        answer="!",
        evidence_sessions=frozenset(evidence),
        sessions=sessions,
    )


def test_sessions_are_sorted_by_date_and_evidence_is_marked() -> None:
    question = _parse_one()

    assert [session.id for session in question.sessions] == ["early", "late"]
    assert question.sessions[1].exchanges == (
        Exchange("My cat is Miso.", "Lovely name.", is_evidence=True),
    )
    assert not question.sessions[0].exchanges[0].is_evidence
    assert format_date(question.date) == "2023/05/30 (Tue) 23:40"


def test_abstention_has_its_own_kind_and_keeps_the_judge_type() -> None:
    question = _parse_one(question_id="q1_abs", question_type="multi-session")

    assert question.kind is Kind.ABSTENTION
    assert question.judge_type is Kind.MULTI_SESSION


def test_a_number_becomes_a_text_answer() -> None:
    assert _parse_one(answer=3).answer == "3"


def test_a_session_listed_twice_is_read_once() -> None:
    raw = _raw_question()
    for key in ("haystack_dates", "haystack_session_ids", "haystack_sessions"):
        values = raw[key]
        assert isinstance(values, list)
        values.append(values[0])

    question = parse_questions(json.dumps([raw]))[0]

    assert [session.id for session in question.sessions] == ["early", "late"]


def test_unpaired_messages_keep_their_text() -> None:
    turns = [
        {"role": "assistant", "content": "a1", "has_answer": True},
        {"role": "user", "content": "u1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "u3"},
    ]

    question = _parse_one(
        haystack_sessions=[turns],
        haystack_dates=["2023/05/20 (Sat) 02:21"],
        haystack_session_ids=["late"],
    )

    assert question.sessions[0].exchanges == (
        Exchange("", "a1", is_evidence=True),
        Exchange("u1", ""),
        Exchange("u2", "a2"),
        Exchange("u3", ""),
    )


def test_a_question_without_a_date_is_rejected() -> None:
    raw = _raw_question()
    del raw["question_date"]

    with pytest.raises(ValidationError):
        parse_questions(json.dumps([raw]))


def test_shrinking_keeps_the_evidence_and_nests() -> None:
    question = _question_of(20, {"s3", "s17"})

    small = shrink_history(question, 5, seed=1)
    large = shrink_history(question, 9, seed=1)

    assert len(small.sessions) == 5
    assert len(large.sessions) == 9
    assert {"s3", "s17"} <= {session.id for session in small.sessions}
    assert set(small.sessions) < set(large.sessions)
    assert [s.date for s in small.sessions] == sorted(s.date for s in small.sessions)
    assert shrink_history(question, 5, seed=1) == small
    assert shrink_history(question, 5, seed=2) != small


def test_shrinking_never_drops_evidence_and_zero_keeps_everything() -> None:
    question = _question_of(6, {"s0", "s1", "s2"})

    assert {s.id for s in shrink_history(question, 2, seed=1).sessions} == {"s0", "s1", "s2"}
    assert shrink_history(question, 0, seed=1) is question


def test_the_halves_of_a_sample_are_balanced_and_separate() -> None:
    questions = [
        _parse_one(question_id=f"{kind}-{n}", question_type=kind)
        for kind in Kind
        if kind is not Kind.ABSTENTION
        for n in range(8)
    ]
    questions += [_parse_one(question_id=f"q{n}_abs") for n in range(8)]
    kinds = {question.id: question.kind for question in questions}

    sample = draw_sample(questions, 3, seed=1)
    larger = draw_sample(questions, 4, seed=1)

    for half in (sample.dev, sample.heldout):
        assert sorted(kinds[i] for i in half) == sorted(list(Kind) * 3)
    assert not set(sample.dev) & set(sample.heldout)
    assert set(sample.dev) < set(larger.dev)
    assert set(sample.heldout) < set(larger.heldout)
    with pytest.raises(ValueError, match="only 8 questions"):
        draw_sample(questions, 5, seed=1)


def test_a_saved_sample_reads_back_and_is_tied_to_the_dataset(tmp_path: Path) -> None:
    path = tmp_path / "sample.json"
    questions = [
        _parse_one(question_id=f"{k}-{n}", question_type=k)
        for k in Kind
        for n in (0, 1)
        if k is not Kind.ABSTENTION
    ]
    questions += [_parse_one(question_id="a_abs"), _parse_one(question_id="b_abs")]
    sample = draw_sample(questions, 1, seed=1)

    write_sample(sample, path)

    assert read_sample(path) == sample
    path.write_text(path.read_text().replace('"dataset_sha256": "', '"dataset_sha256": "0'))
    with pytest.raises(ValueError, match="another dataset version"):
        read_sample(path)


def test_the_committed_sample_is_a_balanced_part_of_the_full_split() -> None:
    sample, split = read_sample(), read_sample(SPLIT_FILE)

    assert len(sample.dev) == len(sample.heldout) == 8 * len(Kind)
    assert len(set(split.dev) | set(split.heldout)) == len(split.dev) + len(split.heldout) == 500
    assert set(sample.dev) < set(split.dev)
    assert set(sample.heldout) < set(split.heldout)
    # The filler sessions are drawn with the seed, so both files must agree on it.
    assert sample.seed == split.seed
