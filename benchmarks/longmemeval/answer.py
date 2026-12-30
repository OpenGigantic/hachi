"""Answer a question from memory, and grade the answer with the authors' judge prompts.

The judge prompts are copied word for word from ``get_anscheck_prompt`` in the
LongMemEval repository's evaluation script (MIT license, commit 9e0b455). The authors
grade with GPT-4o; this benchmark grades with the model in ``model.py``, so its scores
compare with each other and not with published ones.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from benchmarks.longmemeval.dataset import Kind, Question, format_date
from benchmarks.longmemeval.model import CachedClient, ModelCallError, Reply
from hachi.core.llm import Message

# prose: off
# The same words for every system, so only the memory differs. It follows the authors'
# reader prompt, with "memories" in place of "history chats", since Hachi's memory
# isn't a chat log, and a line that allows "I don't know".
_READER_PROMPT = (
    "I will give you what you remember from earlier conversations between you and a user. "
    "Please answer the question based on the relevant memories. If the memories don't hold "
    "the information the question asks for, say that you don't know.\n\n\n"
    "Memories:\n\n{memory}\n\nCurrent Date: {date}\nQuestion: {question}\nAnswer:"
)
_NO_MEMORY = "(none)"

_CORRECT = "\n\nQuestion: {}\n\nCorrect Answer: {}\n\nModel Response: {}\n\nIs the model response correct? Answer yes or no only."  # noqa: E501
_FACT_PROMPT = "I will give you a question, a correct answer, and a response from a model. Please answer yes if the response contains the correct answer. Otherwise, answer no. If the response is equivalent to the correct answer or contains all the intermediate steps to get the correct answer, you should also answer yes. If the response only contains a subset of the information required by the answer, answer no. "  # noqa: E501
_TEMPORAL_PROMPT = (
    _FACT_PROMPT
    + "In addition, do not penalize off-by-one errors for the number of days. If the question asks for the number of days/weeks/months, etc., and the model makes off-by-one errors (e.g., predicting 19 days when the answer is 18), the model's response is still correct. "  # noqa: E501
)
_UPDATE_PROMPT = "I will give you a question, a correct answer, and a response from a model. Please answer yes if the response contains the correct answer. Otherwise, answer no. If the response contains some previous information along with an updated answer, the response should be considered as correct as long as the updated answer is the required answer."  # noqa: E501
_PREFERENCE_PROMPT = "I will give you a question, a rubric for desired personalized response, and a response from a model. Please answer yes if the response satisfies the desired response. Otherwise, answer no. The model does not need to reflect all the points in the rubric. The response is correct as long as it recalls and utilizes the user's personal information correctly.\n\nQuestion: {}\n\nRubric: {}\n\nModel Response: {}\n\nIs the model response correct? Answer yes or no only."  # noqa: E501
_ABSTENTION_PROMPT = "I will give you an unanswerable question, an explanation, and a response from a model. Please answer yes if the model correctly identifies the question as unanswerable. The model could say that the information is incomplete, or some other information is given but the asked information is not.\n\nQuestion: {}\n\nExplanation: {}\n\nModel Response: {}\n\nDoes the model correctly identify the question as unanswerable? Answer yes or no only."  # noqa: E501
# prose: on

_JUDGE_PROMPTS = {
    Kind.SINGLE_USER: _FACT_PROMPT + _CORRECT,
    Kind.SINGLE_ASSISTANT: _FACT_PROMPT + _CORRECT,
    Kind.MULTI_SESSION: _FACT_PROMPT + _CORRECT,
    Kind.TEMPORAL: _TEMPORAL_PROMPT + _CORRECT,
    Kind.KNOWLEDGE_UPDATE: _UPDATE_PROMPT + _CORRECT,
    Kind.PREFERENCE: _PREFERENCE_PROMPT,
    Kind.ABSTENTION: _ABSTENTION_PROMPT,
}
_VERDICT = re.compile(r"\W*(yes|no)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Graded:
    """An answer and the judge's verdict on it."""

    text: str
    correct: bool
    reader: Reply


def answer(question: Question, memory: str, reader: CachedClient, judge: CachedClient) -> Graded:
    """Answer a question from a memory text, then grade the answer.

    Args:
        question: The question.
        memory: What the memory system put in front of the model; may be empty.
        reader: The client that answers.
        judge: The client that grades.
    """
    text = reader.generate([_message(reader_prompt(question, memory))]).content
    return Graded(text=text, correct=grade(question, text, judge), reader=reader.replies[-1])


def grade(question: Question, text: str, judge: CachedClient) -> bool:
    """Return whether the judge accepts an answer."""
    return read_verdict(judge.generate([_message(judge_prompt(question, text))]).content)


def _message(text: str) -> Message:
    return Message(role="user", content=text)


def reader_prompt(question: Question, memory: str) -> str:
    """Build the prompt that asks the question, the same for every memory system."""
    return _READER_PROMPT.format(
        memory=memory.strip() or _NO_MEMORY, date=format_date(question.date), question=question.text
    )


def judge_prompt(question: Question, response: str) -> str:
    """Build the authors' judge prompt for the question's kind."""
    return _JUDGE_PROMPTS[question.kind].format(question.text, question.answer, response)


def read_verdict(text: str) -> bool:
    """Read the judge's yes or no.

    Raises:
        ModelCallError: When the judge said neither, so the answer has no grade.
    """
    match = _VERDICT.match(text)
    if match is None:
        raise ModelCallError(f"the judge answered neither yes nor no: {text[:80]!r}")
    return match.group(1).lower() == "yes"
