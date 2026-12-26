"""Run the benchmark: write each history, recall, answer, and grade.

Every stage saves its output, so an interrupted run goes on where it stopped. The
saved homes and recalls are keyed by a hash of Hachi's source, so a change to Hachi is
measured from scratch, while model answers are reused when the request is the same.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Semaphore
from typing import TypeVar

from benchmarks.longmemeval.agent_worker import KEY_VARIABLE, AgentReply, AgentRequest
from benchmarks.longmemeval.answer import Graded, answer, grade
from benchmarks.longmemeval.code_version import source_root
from benchmarks.longmemeval.dataset import Kind, Question
from benchmarks.longmemeval.ingest import Home, IngestReport, ingest, store_messages, store_raw
from benchmarks.longmemeval.model import READER_MODEL, CachedClient, ReplyCache, prompt_tokens
from benchmarks.longmemeval.plain import PlainIndex, render_sessions
from benchmarks.longmemeval.recall_worker import LIST_SIZES, RecallReply, RecallRequest
from benchmarks.longmemeval.records import (
    HACHI_SYSTEMS,
    AnswerRecord,
    Found,
    IngestRecord,
    QuestionRecord,
    RunRecord,
    Settings,
    Split,
    Store,
    System,
)
from benchmarks.longmemeval.scoring import Source, rank_exchanges, rank_sessions
from hachi.core.errors import HachiError
from hachi.core.llm import BaseLLMClient
from hachi.core.providers import Embedder

T = TypeVar("T")

logger = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
# The benchmark modules that shape a saved home or recall.
_STAGE_MODULES = ("dataset.py", "ingest.py", "recall_worker.py")
_MODEL_FREE_STORES = {Store.RAW: store_raw, Store.MESSAGES: store_messages}
_PLAIN_TOP_K = 5
# A stretch of a message this long in a prompt means that the prompt quotes the message.
_QUOTE_CHARS = 60
# Booting a session and embedding a memory keep a core busy; model calls only wait.
_HEAVY_WORKERS = 2
# A whole turn mostly waits for the model, after a second of booting.
_TURN_WORKERS = 6
_PROCESS_TIMEOUT_SECONDS = 600
_SETTINGS_TOML = """\
[provider]
kind = "anthropic"
model = "{model}"

[memory]
enable_semantic_memory = {semantic}
allow_embedding_download = {semantic}
"""


class WorkerFailedError(HachiError):
    """The process that boots Hachi for a question didn't return a result."""

    def __init__(self, detail: str) -> None:
        """Create the error.

        Args:
            detail: The end of what the process printed.
        """
        super().__init__(f"the Hachi process failed: {detail}", code="benchmark.worker")


@dataclass(frozen=True, slots=True)
class Tools:
    """What a run works with.

    Attributes:
        work: The folder for homes and recalls, outside the repository.
        cache: The saved model answers.
        connect: Returns the real model client, or None to use saved answers only.
        embedder: The embedding model of the plain baseline.
        workers: How many questions wait for the model at once.
    """

    work: Path
    cache: ReplyCache
    connect: Callable[[], BaseLLMClient] | None
    embedder: Embedder
    workers: int


def hash_code() -> str:
    """Hash the code that decides what is stored and recalled."""
    digest = hashlib.sha256()
    root = source_root()
    sources = [(path, path.relative_to(root)) for path in sorted((root / "hachi").rglob("*.py"))]
    sources += [(Path(__file__).with_name(name), Path(name)) for name in _STAGE_MODULES]
    for path, name in sources:
        digest.update(name.as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def run(
    questions: Sequence[Question], settings: Settings, tools: Tools, version: str = ""
) -> RunRecord:
    """Measure every question with every system in the settings.

    Args:
        questions: The questions, with their histories already cut to size.
        settings: What to measure.
        tools: The caches and clients to use.
        version: What to call the code of this process in the results.

    Returns:
        The results, in the order of the questions.
    """
    runner = _Runner(settings, tools, hash_code())
    with ThreadPoolExecutor(tools.workers) as pool:
        records = list(pool.map(runner.measure, questions))
    return RunRecord(
        settings=settings,
        code=runner.code,
        version=version,
        model=READER_MODEL,
        questions=records,
    )


class _Runner:
    """Measures questions; safe to share between threads."""

    def __init__(self, settings: Settings, tools: Tools, code: str) -> None:
        self.code = code
        self._settings = settings
        self._tools = tools
        self._heavy = Semaphore(_HEAVY_WORKERS)
        self._turns = Semaphore(_TURN_WORKERS)
        name = f"{code}-{settings.store}-s{settings.sessions}-x{settings.extraction_repeat}"
        self._folder = tools.work / "homes" / name

    def measure(self, question: Question) -> QuestionRecord:
        """Run every stage for one question."""
        systems = self._settings.systems
        record = QuestionRecord(id=question.id, kind=question.kind)
        evidence = [s for s in question.sessions if s.id in question.evidence_sessions]
        memories = {
            System.NONE: "",
            System.FULL: render_sessions(question.sessions),
            System.EVIDENCE: render_sessions(evidence),
        }
        if System.PLAIN in systems:
            memories[System.PLAIN] = self._search_plain(question, record)
        if HACHI_SYSTEMS.intersection(systems):
            memories |= self._measure_hachi(question, record)
        for system in systems if self._settings.repeats else ():
            if system is System.HACHI_AGENT:
                record.answers[system] = self._take_turns(question)
            else:
                record.answers[system] = self._answer(question, memories[system])
        logger.info("Measured %s (%s)", question.id, question.kind)
        return record

    def _search_plain(self, question: Question, record: QuestionRecord) -> str:
        with self._heavy, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            index = PlainIndex(question, Path(folder) / "plain.db", self._tools.embedder)
            found = {size: index.search(question.text, size) for size in LIST_SIZES}
        record.lists["plain"] = {
            size: locate([index.source(item) for item in items], question)
            for size, items in found.items()
        }
        shown = found[_PLAIN_TOP_K]
        record.prompts[System.PLAIN] = locate([index.source(item) for item in shown], question)
        memory = index.render(shown)
        record.prompt_chars[System.PLAIN] = len(memory)
        return memory

    def _measure_hachi(self, question: Question, record: QuestionRecord) -> dict[System, str]:
        folder = self._folder / question.id
        report = self._ingest(question, folder)
        memories: dict[System, str] = {}
        keyword_reply: RecallReply | None = None
        if System.HACHI_KEYWORD in self._settings.systems:
            keyword_reply = self._recall(question, folder, semantic=False)
            memories[System.HACHI_KEYWORD] = keyword_reply.first_turn
        reply = self._recall(question, folder, semantic=True)
        memories[System.HACHI] = reply.first_turn
        memories[System.HACHI_LATER] = reply.later_turn
        for system, memory in memories.items():
            record.prompt_chars[system] = len(memory)
            record.prompts[system] = (
                locate_messages(memory, question)
                if self._settings.store is Store.MESSAGES
                else locate_in_prompt(memory, report, question)
            )
        if self._settings.store is not Store.MESSAGES:
            if keyword_reply is not None:
                record.lists["hachi-keyword"] = locate_lists(keyword_reply.facts, report, question)
            record.lists["hachi"] = locate_lists(reply.facts, report, question)
            record.lists["hachi episodes"] = locate_lists(
                reply.episodes, report, question, by_exchange=False
            )
            record.ingest = summarize_ingest(question, report, reply)
        if self._settings.store in _MODEL_FREE_STORES:
            # The saved recalls are all a rerun needs, and these homes are large.
            shutil.rmtree(Home(folder).memory_dir.parents[1], ignore_errors=True)
            shutil.rmtree(Home(folder).state_dir.parent, ignore_errors=True)
        return memories

    def _ingest(self, question: Question, folder: Path) -> IngestReport:
        report_path = folder / "ingest.json"
        if report_path.exists():
            return IngestReport.model_validate_json(report_path.read_text(encoding="utf-8"))
        # A home without a report was interrupted; start it again.
        shutil.rmtree(folder, ignore_errors=True)
        if fill := _MODEL_FREE_STORES.get(self._settings.store):
            with self._heavy:
                report = fill(question, Home(folder))
        else:
            report = ingest(question, Home(folder), self._client(self._settings.extraction_repeat))
        report_path.write_text(report.model_dump_json(), encoding="utf-8")
        return report

    def _recall(self, question: Question, folder: Path, *, semantic: bool) -> RecallReply:
        reply_path = folder / f"recall-{'vectors' if semantic else 'keywords'}.json"
        if not reply_path.exists():
            fill = _MODEL_FREE_STORES.get(self._settings.store)
            if fill and not Home(folder).state_dir.exists():
                # An earlier run measured another search and removed the home.
                fill(question, Home(folder))
            with self._heavy, home_copy(Home(folder), semantic=semantic) as copy:
                opening = pick_opening(question)
                request = RecallRequest(home=copy, question=question.text, opening=opening)
                reply = run_worker("recall_worker", copy, request.model_dump_json())
            reply_path.write_text(reply, encoding="utf-8")
        return RecallReply.model_validate_json(reply_path.read_text(encoding="utf-8"))

    def _take_turns(self, question: Question) -> AnswerRecord:
        """Answer with whole Hachi turns, each on its own copy of the home."""
        turns: list[AgentReply] = []
        correct: list[bool] = []
        for repeat in range(self._settings.repeats):
            with self._turns, home_copy(Home(self._folder / question.id), semantic=True) as copy:
                request = AgentRequest(
                    home=copy,
                    question=question.text,
                    date=question.date,
                    cache=self._tools.cache.path,
                    repeat=repeat,
                    offline=self._tools.connect is None,
                )
                reply = run_worker("agent_worker", copy, request.model_dump_json())
            turn = AgentReply.model_validate_json(reply)
            self._tools.cache.add_spend(turn.spend)
            turns.append(turn)
            correct.append(grade(question, turn.text, self._client(repeat)))
        is_dev = self._settings.split is Split.DEV
        return AnswerRecord(
            correct=correct,
            prompt_tokens=statistics.fmean(turn.prompt_tokens for turn in turns),
            output_tokens=statistics.fmean(turn.output_tokens for turn in turns),
            seconds=statistics.fmean(turn.seconds for turn in turns),
            memory=", ".join(tool for turn in turns for tool in turn.tools) if is_dev else "",
            texts=[turn.text for turn in turns] if is_dev else [],
        )

    def _answer(self, question: Question, memory: str) -> AnswerRecord:
        graded: list[Graded] = []
        for repeat in range(self._settings.repeats):
            graded.append(answer(question, memory, self._client(repeat), self._client(repeat)))
        replies = [item.reader for item in graded]
        is_dev = self._settings.split is Split.DEV
        return AnswerRecord(
            correct=[item.correct for item in graded],
            prompt_tokens=statistics.fmean(prompt_tokens(reply.response) for reply in replies),
            output_tokens=statistics.fmean(r.response.usage.output_tokens for r in replies),
            seconds=statistics.fmean(reply.seconds for reply in replies),
            memory=memory if is_dev else "",
            texts=[item.text for item in graded] if is_dev else [],
        )

    def _client(self, repeat: int) -> CachedClient:
        return CachedClient(self._tools.cache, self._tools.connect, repeat=repeat)


@contextmanager
def home_copy(home: Home, *, semantic: bool) -> Generator[Path, None, None]:
    """Give a session a copy of a home, with its settings, and delete it afterward.

    The copy keeps the home as the write path left it: a session writes to its memory.

    Args:
        home: The home the write path filled.
        semantic: Use the embedding model; without it, Hachi searches by keyword.
    """
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        copy = Path(folder) / "home"
        shutil.copytree(home.root, copy)
        (copy / "user").mkdir()
        config = copy / "config" / "hachi" / "settings.toml"
        config.parent.mkdir(parents=True)
        toml = _SETTINGS_TOML.format(model=READER_MODEL, semantic=str(semantic).lower())
        config.write_text(toml, encoding="utf-8")
        yield copy


def run_worker(module: str, home: Path, request: str) -> str:
    """Run one of the worker modules on a home, in its own process.

    Args:
        module: The module's name in this package.
        home: The copy of a home to boot Hachi on.
        request: The worker's request, as JSON.

    Returns:
        The worker's reply, as JSON.

    Raises:
        WorkerFailedError: When the process fails or takes too long.
    """
    request_path, reply_path = home.parent / "request.json", home.parent / "reply.json"
    request_path.write_text(request, encoding="utf-8")
    command = [sys.executable, "-m", f"benchmarks.longmemeval.{module}"]
    try:
        subprocess.run(
            [*command, str(request_path), str(reply_path)],
            env=worker_environment(home),
            cwd=_REPO,
            capture_output=True,
            text=True,
            check=True,
            timeout=_PROCESS_TIMEOUT_SECONDS,
        )
    except subprocess.CalledProcessError as exc:
        raise WorkerFailedError(exc.stderr[-2000:]) from exc
    except subprocess.TimeoutExpired as exc:
        raise WorkerFailedError("it took too long") from exc
    return reply_path.read_text(encoding="utf-8")


def worker_environment(home: Path) -> dict[str, str]:
    """Return an environment whose Hachi folders are in ``home``.

    Hachi gets no API key, so a session's background jobs can't call a model.
    """
    env = {k: v for k, v in os.environ.items() if not k.endswith(("_API_KEY", "_TOKEN"))}
    return env | {
        KEY_VARIABLE: os.environ.get("ANTHROPIC_API_KEY", ""),
        "HOME": str(home / "user"),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_STATE_HOME": str(home / "state"),
        "PYTHONPATH": os.pathsep.join([str(source_root()), str(_REPO)]),
    }


def _source(item: str, report: IngestReport) -> Source | None:
    stored = report.items.get(item)
    return stored.source if stored else None


def evidence_exchanges(question: Question) -> frozenset[Source]:
    """Return the exchanges the dataset marks as holding the answer."""
    return frozenset(
        Source(session.id, position)
        for session in question.sessions
        for position, exchange in enumerate(session.exchanges)
        if exchange.is_evidence
    )


def pick_opening(question: Question) -> str:
    """Return a message on another topic to open a session with, before the question.

    It is the first thing the user said in the newest session without evidence. A made-up
    greeting would match nothing in memory, and Hachi handles that case differently.
    """
    for session in reversed(question.sessions):
        if session.id not in question.evidence_sessions:
            for exchange in session.exchanges:
                if exchange.user.strip():
                    return exchange.user
    return "Hi! Do you have a minute?"


def locate(
    items: Sequence[Source | None], question: Question, *, by_exchange: bool = True
) -> Found:
    """Rank a question's evidence in a list of items."""
    exchanges = evidence_exchanges(question) if by_exchange else frozenset()
    return Found(
        session=rank_sessions(items, question.evidence_sessions),
        exchange=rank_exchanges(items, exchanges) if exchanges else None,
    )


def locate_lists(
    lists: Mapping[int, Sequence[str]],
    report: IngestReport,
    question: Question,
    *,
    by_exchange: bool = True,
) -> dict[int, Found]:
    """Rank a question's evidence in the lists of node ids that Hachi's search returned."""
    return {
        size: locate([_source(i, report) for i in items], question, by_exchange=by_exchange)
        for size, items in lists.items()
    }


def locate_in_prompt(memory: str, report: IngestReport, question: Question) -> Found:
    """Find the evidence in a prompt that holds facts and quotes past messages.

    A fact counts only when its whole text is there, and a message also when a part is.
    """
    facts = [item.source for item in report.items.values() if item.text in memory]
    return locate([*facts, *_quoted_sources(memory, question)], question)


def locate_messages(memory: str, question: Question) -> Found:
    """Find the evidence in a prompt that quotes past messages, whole or in part."""
    return locate(_quoted_sources(memory, question), question)


def _quoted_sources(memory: str, question: Question) -> list[Source]:
    prompt = " ".join(memory.split())
    return [
        Source(session.id, position)
        for session in question.sessions
        for position, exchange in enumerate(session.exchanges)
        if _is_quoted(exchange.user, prompt) or _is_quoted(exchange.assistant, prompt)
    ]


def _is_quoted(message: str, prompt: str) -> bool:
    text = " ".join(message.split())
    last = max(1, len(text) - _QUOTE_CHARS + 1)
    return bool(text) and any(
        text[start : start + _QUOTE_CHARS] in prompt for start in range(0, last, _QUOTE_CHARS // 3)
    )


def summarize_ingest(question: Question, report: IngestReport, reply: RecallReply) -> IngestRecord:
    """Sum up what the write path stored and cost."""
    exchanges = evidence_exchanges(question)
    return IngestRecord(
        exchanges=report.exchanges,
        nodes=sum(1 for item in report.items.values() if item.exchange is not None),
        overwritten=report.overwritten,
        failed=sum(n for status, n in report.statuses.items() if status.startswith("error")),
        evidence_stored=(
            any(item.source in exchanges for item in report.items.values()) if exchanges else None
        ),
        input_tokens=report.input_tokens,
        output_tokens=report.output_tokens,
        model_seconds=report.model_seconds,
        write_seconds=report.write_seconds,
        search_seconds=reply.search_seconds,
    )


def pick_questions(questions: Sequence[Question], ids: Sequence[str], limit: int) -> list[Question]:
    """Return the sampled questions in sample order, at most ``limit`` of each kind."""
    by_id = {question.id: question for question in questions}
    picked: list[Question] = []
    taken = dict.fromkeys(Kind, 0)
    for question_id in ids:
        question = by_id[question_id]
        if limit and taken[question.kind] >= limit:
            continue
        taken[question.kind] += 1
        picked.append(question)
    return picked
