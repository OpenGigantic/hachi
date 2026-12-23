"""The result file of a run, and the settings that produced it."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel

from benchmarks.longmemeval.dataset import Kind
from benchmarks.longmemeval.scoring import Ranks


class System(StrEnum):
    """What the reader model is given to answer from.

    Attributes:
        NONE: Nothing: what the model answers without any memory.
        FULL: The whole history.
        EVIDENCE: The evidence sessions in full: the most this reader can do.
        PLAIN: The top 5 raw exchanges from keyword and vector search.
        HACHI: What Hachi puts in the prompt when the question opens a session.
        HACHI_LATER: The same when the question follows a message on another topic.
        HACHI_KEYWORD: As HACHI, before the embedding model is downloaded.
        HACHI_AGENT: A whole Hachi turn, which may also call its memory tools.
    """

    NONE = "none"
    FULL = "full"
    EVIDENCE = "evidence"
    PLAIN = "plain"
    HACHI = "hachi"
    HACHI_LATER = "hachi-later"
    HACHI_KEYWORD = "hachi-keyword"
    HACHI_AGENT = "hachi-agent"


HACHI_SYSTEMS = frozenset(
    {System.HACHI, System.HACHI_LATER, System.HACHI_KEYWORD, System.HACHI_AGENT}
)


class Split(StrEnum):
    """The half of the sample to run."""

    DEV = "dev"
    HELDOUT = "heldout"


class Store(StrEnum):
    """What the memory holds.

    Attributes:
        EXTRACTED: The facts that Hachi's extraction model wrote.
        RAW: Every exchange as it was said, stored as a memory without a model.
        MESSAGES: Nothing but the log of past messages, as without any saved facts. A
            version that recalls past messages finds them there.
    """

    EXTRACTED = "extracted"
    RAW = "raw"
    MESSAGES = "messages"


class Settings(BaseModel):
    """What a run measures.

    Attributes:
        split: The half of the sample.
        systems: The systems to measure.
        store: What Hachi's memory holds.
        sessions: The most sessions in a history; 0 keeps the full one.
        repeats: How many times each question is answered and graded; 0 measures
            recall only.
        extraction_repeat: Which repeat of the extraction to use; a new number asks
            the model to extract everything again.
        limit: Only the first questions of each kind; 0 runs them all.
    """

    split: Split = Split.DEV
    systems: list[System]
    store: Store = Store.EXTRACTED
    sessions: int = 12
    repeats: int = 1
    extraction_repeat: int = 0
    limit: int = 0


class Found(BaseModel):
    """Which evidence a list or a prompt holds.

    Attributes:
        session: Ranks of the evidence sessions.
        exchange: Ranks of the evidence exchanges, or None when the dataset marks none
            or the items cover whole sessions.
    """

    session: Ranks
    exchange: Ranks | None


class IngestRecord(BaseModel):
    """What the write path did with one history.

    Attributes:
        exchanges: How many exchanges went in.
        nodes: How many facts were stored, without episodes.
        overwritten: How many times a later exchange replaced a node's text.
        failed: How many extraction jobs ended in an error status.
        evidence_stored: Whether any fact came from an evidence exchange.
        input_tokens: Tokens the extraction prompts used.
        output_tokens: Tokens the extraction replies used.
        model_seconds: How long the extraction calls took in total.
        write_seconds: How long the rest of the write path took in total.
        search_seconds: The median time of one fact search.
    """

    exchanges: int
    nodes: int
    overwritten: int
    failed: int
    evidence_stored: bool | None
    input_tokens: int
    output_tokens: int
    model_seconds: float
    write_seconds: float
    search_seconds: float


class AnswerRecord(BaseModel):
    """One system's answers to one question, one entry per repeat.

    Attributes:
        correct: The judge's verdicts.
        prompt_tokens: The tokens of the reader's prompt.
        output_tokens: The mean tokens of the reader's replies.
        seconds: The mean time of the reader's replies.
        memory: The memory text; empty in a held-out run.
        texts: The answers; empty in a held-out run.
    """

    correct: list[bool]
    prompt_tokens: float
    output_tokens: float
    seconds: float
    memory: str = ""
    texts: list[str] = []


class QuestionRecord(BaseModel):
    """Everything measured for one question.

    Attributes:
        id: The question.
        kind: What it tests.
        lists: For each search and list size, the evidence among the items found.
        prompts: For each system, the evidence that reached the prompt whole. The ranks
            only say whether it's there, since a prompt has no single order.
        prompt_chars: For each system, how many characters memory put in the prompt.
        ingest: What the write path did.
        answers: For each system, its answers.
    """

    id: str
    kind: Kind
    lists: dict[str, dict[int, Found]] = {}
    prompts: dict[System, Found] = {}
    prompt_chars: dict[System, int] = {}
    ingest: IngestRecord | None = None
    answers: dict[System, AnswerRecord] = {}


class RunRecord(BaseModel):
    """A run's settings and results.

    Attributes:
        settings: What was measured.
        code: A hash of the code that writes and recalls memory.
        version: The git revision or the folder of Hachi's code; empty for the code next
            to the benchmark.
        model: The model that extracted, answered, and graded.
        questions: The results.
    """

    settings: Settings
    code: str
    version: str = ""
    model: str
    questions: list[QuestionRecord]

    def save(self, path: Path) -> None:
        """Write the result file."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=1) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> RunRecord:
        """Read a result file."""
        return cls.model_validate_json(path.read_text(encoding="utf-8"))

    def accuracy_by_question(self, system: System) -> dict[str, float]:
        """Return the share of repeats each question got right with one system."""
        return {
            question.id: sum(record.correct) / len(record.correct)
            for question in self.questions
            if (record := question.answers.get(system)) is not None
        }
