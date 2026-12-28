"""Run the long-term memory benchmark.

Usage:
    uv run python -m benchmarks.longmemeval download
    uv run python -m benchmarks.longmemeval recall --out recall.json
    uv run python -m benchmarks.longmemeval run --out dev.json
    uv run python -m benchmarks.longmemeval report dev.json
    uv run python -m benchmarks.longmemeval compare before.json after.json --system hachi
    uv run python -m benchmarks.longmemeval sheet dev.json --out sheet.jsonl
    uv run python -m benchmarks.longmemeval check-judge dev.json sheet.jsonl

``recall`` scores what recall finds and calls no model. It covers every question of one
half of the dataset, with the exchanges stored as they were said, or the smaller sample
with the facts that an earlier ``run`` extracted. ``run`` also answers and grades the
sample's questions, and needs ANTHROPIC_API_KEY unless ``--offline`` is given.

Tune on the ``dev`` half only, and score ``heldout`` once, at the end of a change.

``--work``, before the command, is a folder outside the repository for the dataset, the
memory homes, and the saved model answers. No command uses your own Hachi folders.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path

from benchmarks.longmemeval import judge_check
from benchmarks.longmemeval.code_version import (
    UnknownVersionError,
    find_source,
    rerun_with,
    source_root,
)
from benchmarks.longmemeval.dataset import (
    SPLIT_FILE,
    Question,
    download,
    draw_sample,
    load_questions,
    read_sample,
    shrink_history,
    write_sample,
)
from benchmarks.longmemeval.model import ReplyCache, connect_anthropic
from benchmarks.longmemeval.recall import report_recall, report_recall_change
from benchmarks.longmemeval.records import RunRecord, Settings, Split, Store, System
from benchmarks.longmemeval.report import (
    report_accuracy_change,
    report_answers,
    report_ingest,
    report_noise,
)
from benchmarks.longmemeval.runner import Tools, pick_questions, run
from hachi.core.config import get_hachi_paths
from hachi.core.memory import MINILM_NAME, MiniLMEmbedder

_RECALL_SYSTEMS = [System.PLAIN, System.HACHI, System.HACHI_LATER, System.HACHI_KEYWORD]
_ANSWER_SYSTEMS = [
    System.NONE,
    System.FULL,
    System.EVIDENCE,
    System.PLAIN,
    System.HACHI,
    System.HACHI_LATER,
]


def main(argv: list[str] | None = None) -> int:
    """Parse the command line and run one command."""
    argv = sys.argv[1:] if argv is None else argv
    args = _build_parser().parse_args(argv, argparse.Namespace(argv=argv))
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("benchmarks").setLevel(logging.INFO)
    command: Callable[[argparse.Namespace], None] = args.command
    command(args)
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="benchmarks.longmemeval")
    parser.add_argument(
        "--work",
        type=Path,
        default=Path.home() / ".cache" / "hachi-benchmarks" / "longmemeval",
        help="folder for the dataset, homes, and saved answers",
    )
    commands = parser.add_subparsers(required=True)
    commands.add_parser("download", help="get the dataset").set_defaults(command=_download)

    sample = commands.add_parser("sample", help="draw the fixed sample again")
    sample.add_argument("--per-kind", type=int, required=True)
    sample.add_argument("--seed", type=int, required=True)
    sample.set_defaults(command=_sample)

    recall = commands.add_parser("recall", help="score recall only, without model calls")
    recall.add_argument("--split", type=Split, choices=list(Split), default=Split.DEV)
    recall.add_argument(
        "--systems", type=System, choices=_RECALL_SYSTEMS, nargs="+", default=_RECALL_SYSTEMS
    )
    recall.add_argument("--store", type=Store, choices=list(Store), default=Store.RAW)
    recall.add_argument("--out", type=Path, required=True)
    _add_scope(recall)
    recall.set_defaults(command=_recall)

    measure = commands.add_parser("run", help="answer, grade, and save the results")
    measure.add_argument("--split", type=Split, choices=list(Split), default=Split.DEV)
    measure.add_argument(
        "--systems", type=System, choices=list(System), nargs="+", default=_ANSWER_SYSTEMS
    )
    measure.add_argument("--store", type=Store, choices=list(Store), default=Store.EXTRACTED)
    measure.add_argument("--repeats", type=int, default=1, help="answers per question")
    measure.add_argument("--extraction-repeat", type=int, default=0, help="extract again")
    measure.add_argument("--workers", type=int, default=24)
    measure.add_argument("--offline", action="store_true", help="use saved answers only")
    measure.add_argument("--out", type=Path, required=True)
    _add_scope(measure)
    measure.set_defaults(command=_run)

    versions = commands.add_parser(
        "versions", help="run two versions of Hachi on the same questions, and compare them"
    )
    versions.add_argument("before", help="a git revision, or a folder with src/hachi")
    versions.add_argument("after", help="the version to compare it with")
    versions.add_argument("--split", type=Split, choices=list(Split), default=Split.DEV)
    versions.add_argument(
        "--systems",
        type=System,
        choices=_RECALL_SYSTEMS,
        nargs="+",
        default=[System.HACHI],
    )
    versions.add_argument("--store", type=Store, choices=list(Store), default=Store.EXTRACTED)
    versions.add_argument("--repeats", type=int, default=3, help="0 scores recall only")
    versions.add_argument("--offline", action="store_true", help="use saved answers only")
    versions.add_argument("--out", type=Path, required=True, help="folder for the results")
    _add_scope(versions, code=False)
    versions.set_defaults(command=_compare_versions)

    report = commands.add_parser("report", help="print the tables of a run")
    report.add_argument("results", type=Path)
    report.set_defaults(command=_report)

    compare = commands.add_parser("compare", help="compare two runs, question by question")
    compare.add_argument("before", type=Path)
    compare.add_argument("after", type=Path)
    compare.add_argument("--system", type=System, choices=list(System), default=System.HACHI)
    compare.add_argument("--baseline", type=System, choices=list(System))
    compare.set_defaults(command=_compare)

    sheet = commands.add_parser("sheet", help="write answers to grade by hand")
    sheet.add_argument("results", type=Path)
    sheet.add_argument("--count", type=int, default=60)
    sheet.add_argument("--seed", type=int, default=0)
    sheet.add_argument("--out", type=Path, required=True)
    sheet.set_defaults(command=_sheet)

    check = commands.add_parser("check-judge", help="compare the judge with your grades")
    check.add_argument("results", type=Path)
    check.add_argument("sheet", type=Path)
    check.set_defaults(command=_check_judge)
    return parser


def _add_scope(parser: argparse.ArgumentParser, *, code: bool = True) -> None:
    parser.add_argument(
        "--sessions", type=int, help="history size, 0 for all (default: 12 if extracted, else all)"
    )
    parser.add_argument("--limit", type=int, default=0, help="questions per kind; 0 for all")
    if code:
        parser.add_argument(
            "--code",
            default="",
            help="measure this git revision or folder instead of the code next to the benchmark",
        )


def _download(args: argparse.Namespace) -> None:
    print(download(args.work / "data"))


def _sample(args: argparse.Namespace) -> None:
    questions = load_questions(download(args.work / "data"))
    write_sample(draw_sample(questions, args.per_kind, args.seed))


def _recall(args: argparse.Namespace) -> None:
    settings = Settings(
        split=args.split,
        systems=args.systems,
        store=args.store,
        sessions=_count_sessions(args),
        repeats=0,
        limit=args.limit,
    )
    _measure(args, settings, key=None, workers=4)


def _run(args: argparse.Namespace) -> None:
    key = None if args.offline else os.environ.get("ANTHROPIC_API_KEY")
    if not (key or args.offline):
        sys.exit("Set ANTHROPIC_API_KEY, or add --offline to use saved answers only.")
    settings = Settings(
        split=args.split,
        systems=args.systems,
        store=args.store,
        sessions=_count_sessions(args),
        repeats=args.repeats,
        extraction_repeat=args.extraction_repeat,
        limit=args.limit,
    )
    _measure(args, settings, key=key, workers=args.workers)


def _count_sessions(args: argparse.Namespace) -> int:
    if args.sessions is not None:
        return int(args.sessions)
    return 12 if args.store is Store.EXTRACTED else 0


def _compare_versions(args: argparse.Namespace) -> None:
    """Measure two versions with the same command, then print each one and the differences."""
    # Plain search is the same for every version, so only the second run measures it.
    hachi = [system for system in args.systems if system is not System.PLAIN]
    if not hachi:
        sys.exit("Name a Hachi system to compare.")
    try:
        for version in (args.before, args.after):  # before paying for the first one
            find_source(version, args.work / "code")
    except UnknownVersionError as exc:
        sys.exit(str(exc))
    shared = ["--split", args.split, "--store", args.store, "--limit", str(args.limit)]
    shared += ["--sessions", str(_count_sessions(args))]
    if args.repeats:
        shared += ["--repeats", str(args.repeats), *(["--offline"] if args.offline else [])]
    runs = []
    for name, version, systems in (
        ("before", args.before, hachi),
        ("after", args.after, args.systems),
    ):
        out = args.out / f"{name}.json"
        command = ["run" if args.repeats else "recall", "--code", version, "--out", str(out)]
        main(["--work", str(args.work), *command, *shared, "--systems", *systems])
        runs.append(RunRecord.load(out))
    for results in runs:
        _print_results(results)
        print()
    before, after = runs
    for system in hachi:
        print(f"{system}: {before.version} to {after.version}\n")
        _print_changes(before, after, system, system)
        if System.PLAIN in args.systems:
            print(f"\nplain to {system}, both from {after.version}\n")
            _print_changes(after, after, System.PLAIN, system)


def _measure(
    args: argparse.Namespace, settings: Settings, *, key: str | None, workers: int
) -> None:
    """Run the benchmark and save the results. Without a key, only saved answers are used."""
    work: Path = args.work
    version = ""
    if args.code:
        version, source = find_source(args.code, work / "code")
        if source != source_root():
            if status := rerun_with(source, args.argv):
                sys.exit(status)
            return
    questions = _pick(load_questions(download(work / "data")), settings)
    _isolate(work)
    # Hachi's extraction checks that a key is set before it calls the client it was given.
    os.environ["ANTHROPIC_API_KEY"] = key or "offline"
    model_dir = get_hachi_paths().cache_dir / "models" / MINILM_NAME
    cache = ReplyCache(work / "replies.db")
    tools = Tools(
        work=work,
        cache=cache,
        connect=connect_anthropic(key) if key else None,
        embedder=MiniLMEmbedder(model_dir, allow_download=True),
        workers=workers,
    )
    try:
        run(questions, settings, tools, version).save(args.out)
    finally:
        spend = cache.spend
        print(
            f"{spend.calls} model calls, {spend.input_tokens:,} tokens in,"
            f" {spend.output_tokens:,} out, about ${spend.dollars:.2f}",
            file=sys.stderr,
        )
        cache.close()


def _pick(questions: list[Question], settings: Settings) -> list[Question]:
    """Choose the settings' questions, with their histories cut to size."""
    # Extraction costs model calls, so it covers the small sample and the rest every question.
    sample = read_sample() if settings.store is Store.EXTRACTED else read_sample(SPLIT_FILE)
    ids = sample.dev if settings.split is Split.DEV else sample.heldout
    return [
        shrink_history(question, settings.sessions, sample.seed)
        for question in pick_questions(questions, ids, settings.limit)
    ]


def _isolate(work: Path) -> None:
    """Point every Hachi folder of this process at the work folder, and turn off the keyring."""
    home = work / "home"
    home.mkdir(parents=True, exist_ok=True)
    os.environ |= {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_STATE_HOME": str(home / "state"),
        "XDG_CACHE_HOME": str(work / "cache"),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        "HACHI_DISABLE_DOTENV_AUTOLOAD": "1",
    }
    used = get_hachi_paths().data_dir
    if not used.resolve().is_relative_to(work.resolve()):
        sys.exit(f"Hachi would use {used}, outside {work}. This platform isn't supported.")


def _report(args: argparse.Namespace) -> None:
    _print_results(RunRecord.load(args.results))


def _print_results(results: RunRecord) -> None:
    settings = results.settings
    print(
        f"{len(results.questions)} questions, {settings.split} half, {settings.store} memory,"
        f" at most {settings.sessions or 'all'} sessions,"
        f" version {results.version or 'next to the benchmark'}, code {results.code}\n"
    )
    tables = [report_recall(results), report_ingest(results)]
    if settings.repeats:
        tables += [report_answers(results), report_noise(results)]
    print("\n\n".join(table for table in tables if table))


def _compare(args: argparse.Namespace) -> None:
    before, after = RunRecord.load(args.before), RunRecord.load(args.after)
    _print_changes(before, after, args.baseline or args.system, args.system)


def _print_changes(before: RunRecord, after: RunRecord, old: System, new: System) -> None:
    print(report_recall_change(before, after, old, new))
    if before.settings.repeats and after.settings.repeats:
        print("\n" + report_accuracy_change(before, after, old, new))


def _sheet(args: argparse.Namespace) -> None:
    results = RunRecord.load(args.results)
    questions = load_questions(download(args.work / "data"))
    judge_check.write_sheet(results, questions, args.out, count=args.count, seed=args.seed)


def _check_judge(args: argparse.Namespace) -> None:
    print(judge_check.report_agreement(RunRecord.load(args.results), args.sheet))


if __name__ == "__main__":
    sys.exit(main())
