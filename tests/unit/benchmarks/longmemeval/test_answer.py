"""Tests for the reader prompt, the judge prompts, and the verdict parser."""

from __future__ import annotations

from datetime import datetime

import pytest

from benchmarks.longmemeval.answer import judge_prompt, read_verdict, reader_prompt
from benchmarks.longmemeval.dataset import Kind, Question
from benchmarks.longmemeval.model import ModelCallError


def _question(kind: Kind) -> Question:
    return Question(
        id="q",
        kind=kind,
        judge_type=Kind.SINGLE_USER,
        text="What is my cat called?",
        date=datetime(2023, 5, 30, 23, 40),  # noqa: DTZ001 (the dataset has no time zone)
        answer="Miso {the second}",
        evidence_sessions=frozenset({"s"}),
        sessions=(),
    )


@pytest.mark.parametrize(
    ("kind", "phrase"),
    [
        (Kind.SINGLE_USER, "Correct Answer: Miso {the second}"),
        (Kind.TEMPORAL, "do not penalize off-by-one errors"),
        (Kind.KNOWLEDGE_UPDATE, "the updated answer is the required answer"),
        (Kind.PREFERENCE, "Rubric: Miso {the second}"),
        (Kind.ABSTENTION, "Explanation: Miso {the second}"),
    ],
)
def test_each_kind_gets_the_authors_prompt_for_it(kind: Kind, phrase: str) -> None:
    prompt = judge_prompt(_question(kind), "It's {Miso}.")

    assert phrase in prompt
    assert "Model Response: It's {Miso}." in prompt
    assert prompt.endswith("Answer yes or no only.")


def test_the_reader_sees_the_memory_the_date_and_the_question() -> None:
    prompt = reader_prompt(_question(Kind.SINGLE_USER), "The cat is {Miso}.")

    assert "Memories:\n\nThe cat is {Miso}.\n\n" in prompt
    assert "Current Date: 2023/05/30 (Tue) 23:40\nQuestion: What is my cat called?" in prompt


def test_an_empty_memory_is_said_to_be_empty() -> None:
    assert "Memories:\n\n(none)\n\n" in reader_prompt(_question(Kind.SINGLE_USER), "  \n")


@pytest.mark.parametrize(
    ("text", "correct"),
    [("yes", True), ("Yes.", True), ("**No**", False), (" no, it isn't", False)],
)
def test_verdicts(text: str, correct: bool) -> None:
    assert read_verdict(text) is correct


@pytest.mark.parametrize("text", ["", "Nobody knows", "The answer is yes"])
def test_an_unclear_verdict_is_an_error_and_not_a_wrong_answer(text: str) -> None:
    with pytest.raises(ModelCallError):
        read_verdict(text)
