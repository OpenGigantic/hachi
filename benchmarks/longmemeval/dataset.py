"""LongMemEval: download it at a pinned version, parse it, and draw the fixed sample.

LongMemEval (Wu et al., ICLR 2025) asks 500 questions, each about its own history of
about 48 chat sessions. The cleaned release is on Hugging Face under the MIT license.
The files stay outside this repository; only question ids are kept here, in
``sample.json``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict, TypeAdapter

from hachi.core.storage import atomic_write_chunks

REVISION = "98d7416c24c778c2fee6e6f3006e7a073259d48f"
FILE_NAME = "longmemeval_s_cleaned.json"
SHA256 = "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
URL = (
    f"https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/{REVISION}/{FILE_NAME}"
)
# The small sample, for answers that cost model calls.
SAMPLE_FILE = Path(__file__).with_name("sample.json")
# Every question, split into the same halves. The sample is a part of each half.
SPLIT_FILE = Path(__file__).with_name("split.json")

_DATE_FORMAT = "%Y/%m/%d (%a) %H:%M"


class Kind(StrEnum):
    """What a question tests; the six LongMemEval types, and abstention."""

    SINGLE_USER = "single-session-user"
    SINGLE_ASSISTANT = "single-session-assistant"
    PREFERENCE = "single-session-preference"
    MULTI_SESSION = "multi-session"
    TEMPORAL = "temporal-reasoning"
    KNOWLEDGE_UPDATE = "knowledge-update"
    ABSTENTION = "abstention"


@dataclass(frozen=True, slots=True)
class Exchange:
    """One user message and the reply to it.

    Attributes:
        user: The user's message; empty when a session opens with the assistant.
        assistant: The reply; empty when the user got none.
        is_evidence: Whether the dataset marks either message as holding the answer.
    """

    user: str
    assistant: str
    is_evidence: bool = False


@dataclass(frozen=True, slots=True)
class Session:
    """One past chat session."""

    id: str
    date: datetime
    exchanges: tuple[Exchange, ...]


@dataclass(frozen=True, slots=True)
class Question:
    """One benchmark question and the history it is asked about.

    Attributes:
        id: The dataset's question id.
        kind: What the question tests; abstention questions have their own kind.
        judge_type: The dataset's question type, which picks the judge prompt.
        text: The question.
        date: When it is asked.
        answer: The reference answer, or a rubric for preference questions.
        evidence_sessions: The sessions that hold the answer.
        sessions: The history, oldest first.
    """

    id: str
    kind: Kind
    judge_type: Kind
    text: str
    date: datetime
    answer: str
    evidence_sessions: frozenset[str]
    sessions: tuple[Session, ...]


@dataclass(frozen=True, slots=True)
class Sample:
    """A fixed choice of questions, in two halves.

    Attributes:
        seed: The seed the questions and the filler sessions are drawn with.
        dev: Question ids to develop against.
        heldout: Question ids nobody tunes on.
    """

    seed: int
    dev: tuple[str, ...]
    heldout: tuple[str, ...]


class _RawTurn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: str
    content: str
    has_answer: bool | None = None


class _RawQuestion(BaseModel):
    model_config = ConfigDict(extra="ignore")

    question_id: str
    question_type: str
    question: str
    question_date: str
    answer: str | int
    answer_session_ids: list[str]
    haystack_dates: list[str]
    haystack_session_ids: list[str]
    haystack_sessions: list[list[_RawTurn]]


class _RawSample(BaseModel):
    model_config = ConfigDict(extra="ignore")

    seed: int
    dataset_sha256: str
    dev: list[str]
    heldout: list[str]


def download(folder: Path) -> Path:
    """Download the dataset into ``folder`` unless a verified copy is there.

    Args:
        folder: Where to keep the file; use a folder outside the repository.

    Returns:
        The path of the verified file.

    Raises:
        ChecksumError: When the downloaded file doesn't match the pinned hash.
        httpx.HTTPError: When the download fails.
    """
    path = folder / FILE_NAME
    if path.is_file() and _sha256(path) == SHA256:
        return path
    with httpx.stream("GET", URL, follow_redirects=True, timeout=120.0) as response:
        response.raise_for_status()
        atomic_write_chunks(path, response.iter_bytes(), sha256=SHA256)
    return path


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def load_questions(path: Path) -> list[Question]:
    """Read every question from the file :func:`download` returned."""
    return parse_questions(path.read_bytes())


def parse_questions(data: str | bytes) -> list[Question]:
    """Validate and parse questions from JSON in the dataset's format."""
    return [_parse_question(raw) for raw in TypeAdapter(list[_RawQuestion]).validate_json(data)]


def _parse_question(raw: _RawQuestion) -> Question:
    # Some histories list a filler session twice; a person has each chat once.
    sessions: dict[str, Session] = {}
    dated = zip(raw.haystack_session_ids, raw.haystack_dates, raw.haystack_sessions, strict=True)
    for session_id, date, turns in dated:
        if session_id not in sessions:
            sessions[session_id] = Session(session_id, parse_date(date), pair_turns(turns))
    judge_type = Kind(raw.question_type)
    return Question(
        id=raw.question_id,
        kind=Kind.ABSTENTION if raw.question_id.endswith("_abs") else judge_type,
        judge_type=judge_type,
        text=raw.question,
        date=parse_date(raw.question_date),
        answer=str(raw.answer),
        evidence_sessions=frozenset(raw.answer_session_ids),
        # The file isn't always in date order. The sort is stable, so ties keep its order.
        sessions=tuple(sorted(sessions.values(), key=lambda session: session.date)),
    )


def parse_date(text: str) -> datetime:
    """Parse a dataset date such as ``2023/05/20 (Sat) 02:21``."""
    return datetime.strptime(text, _DATE_FORMAT)  # noqa: DTZ007 (the dataset has no time zone)


def format_date(date: datetime) -> str:
    """Write a date the way the dataset does."""
    return date.strftime(_DATE_FORMAT)


def pair_turns(turns: Iterable[_RawTurn]) -> tuple[Exchange, ...]:
    """Pair each user message with the reply that follows it.

    A session may open with the assistant or hold two messages in a row from one side;
    each unpaired message becomes an exchange of its own, so no text is lost.
    """
    exchanges: list[Exchange] = []
    waiting: _RawTurn | None = None
    for turn in turns:
        if turn.role == "user":
            if waiting is not None:
                exchanges.append(_exchange(waiting, None))
            waiting = turn
        else:
            exchanges.append(_exchange(waiting, turn))
            waiting = None
    if waiting is not None:
        exchanges.append(_exchange(waiting, None))
    return tuple(exchanges)


def _exchange(user: _RawTurn | None, assistant: _RawTurn | None) -> Exchange:
    return Exchange(
        user=user.content if user else "",
        assistant=assistant.content if assistant else "",
        is_evidence=any(turn is not None and bool(turn.has_answer) for turn in (user, assistant)),
    )


def shrink_history(question: Question, max_sessions: int, seed: int) -> Question:
    """Keep every evidence session and fill up with the question's own filler sessions.

    The filler is drawn by hashing, so it's the same on every machine, and a larger
    history contains every smaller one.

    Args:
        question: The question with its full history.
        max_sessions: The most sessions to keep; 0 keeps them all. Evidence is never
            dropped, even past this number.
        seed: The sample's seed.

    Returns:
        The question with the smaller history, still oldest first.
    """
    if max_sessions <= 0:
        return question
    filler = [s.id for s in question.sessions if s.id not in question.evidence_sessions]
    filler.sort(key=lambda session_id: _draw(seed, question.id, session_id))
    room = max(0, max_sessions - len(question.evidence_sessions))
    kept = question.evidence_sessions | set(filler[:room])
    return replace(question, sessions=tuple(s for s in question.sessions if s.id in kept))


def draw_sample(questions: Sequence[Question], per_kind: int, seed: int) -> Sample:
    """Draw the same number of questions of each kind for each half of the sample.

    Args:
        questions: Every question in the dataset.
        per_kind: How many questions of each kind each half gets.
        seed: Changes which questions are drawn.

    Returns:
        The sample. Raising ``per_kind`` keeps the questions a smaller one had.

    Raises:
        ValueError: When the dataset has too few questions of a kind.
    """
    dev: list[str] = []
    heldout: list[str] = []
    for kind in Kind:
        ids = sorted((q.id for q in questions if q.kind is kind), key=lambda i: _draw(seed, i))
        if len(ids) < 2 * per_kind:
            raise ValueError(f"only {len(ids)} questions of kind {kind}; need {2 * per_kind}")
        dev += ids[0 : 2 * per_kind : 2]
        heldout += ids[1 : 2 * per_kind : 2]
    return Sample(seed=seed, dev=tuple(dev), heldout=tuple(heldout))


def _draw(seed: int, *parts: str) -> str:
    return hashlib.sha256(":".join((str(seed), *parts)).encode()).hexdigest()


def write_sample(sample: Sample, path: Path = SAMPLE_FILE) -> None:
    """Save the sample's ids, with the dataset version they belong to."""
    record = {
        "dataset": URL,
        "dataset_sha256": SHA256,
        "seed": sample.seed,
        "dev": sample.dev,
        "heldout": sample.heldout,
    }
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def read_sample(path: Path = SAMPLE_FILE) -> Sample:
    """Read the saved sample.

    Raises:
        ValueError: When the sample was drawn from another version of the dataset.
    """
    raw = _RawSample.model_validate_json(path.read_text(encoding="utf-8"))
    if raw.dataset_sha256 != SHA256:
        raise ValueError(f"{path} was drawn from another dataset version; draw it again")
    return Sample(seed=raw.seed, dev=tuple(raw.dev), heldout=tuple(raw.heldout))
