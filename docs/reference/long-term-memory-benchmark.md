# Long-term memory benchmark

This benchmark measures whether Hachi remembers what people told it in earlier sessions.
It uses LongMemEval, a public dataset of 500 questions about long chat histories, and the code is in `benchmarks/longmemeval`.
The [memory recall benchmark](memory-benchmark.md) is smaller: it checks that a search finds one stored fact among 60.

## What it measures

Each question comes with about 48 past sessions, a date, a reference answer, and labels for the messages that hold the answer.
There are six kinds of question: a fact the user gave, a fact the assistant gave, a preference, facts spread over several sessions, dates, and facts that changed.
A seventh kind, abstention, asks about something the user never said.

There are two levels, and they answer different questions.

Recall asks whether the messages that hold the answer are among the items Hachi's search returns, at 1, 5, 10, and 20 items, and whether they reach the prompt.
It calls no model, so it covers all 500 questions.
By default it stores every exchange as it was said, which measures search and the prompt without extraction.
With `--store extracted`, it uses the facts that an earlier `run` extracted.
With `--store messages`, it stores nothing in the memory and only logs the messages, which measures how Hachi recalls past messages.

Answers go through the whole path: the sessions are written in order through `MemoryManager.complete_task`, a new session is booted with `boot_agent`, and a model answers from what memory put in the prompt.
The dataset authors' judge prompts grade the answer.
Extraction costs model calls, so this covers a sample of 56 questions in each half, with histories cut to 12 sessions.
With `--store messages` there is no extraction, and `run` covers the whole half with full histories.

## What Hachi is compared with

| System | What the model answers from |
|:--|:--|
| `none` | Nothing. |
| `full` | The whole history. |
| `evidence` | The sessions that hold the answer, and nothing else. |
| `plain` | The 5 best exchanges from keyword and vector search over the raw messages, with their dates. |
| `hachi` | What Hachi puts in the prompt when the question opens a session. |
| `hachi-later` | The same when the question follows a message on another topic. |
| `hachi-keyword` | As `hachi`, before the embedding model is downloaded. |
| `hachi-agent` | A whole Hachi turn, which can also call its memory search tools. |

A memory that scores below `plain` loses more than it adds.

## Running it

```bash
uv sync --extra dev --extra memory
uv run python -m benchmarks.longmemeval recall --out recall.json   # no model calls
uv run python -m benchmarks.longmemeval run --repeats 3 --out answers.json
uv run python -m benchmarks.longmemeval report answers.json
```

`run` needs `ANTHROPIC_API_KEY`.
The dataset (277 MB), the memory homes, and the saved model answers go in `~/.cache/hachi-benchmarks/longmemeval`, or the folder you give with `--work` before the command.
The benchmark checks that Hachi's own folders are inside that folder, so it never reads or changes your memory.
An interrupted run continues where it stopped, and a model is only asked again when a request changes.
Each run prints how many calls it made and what they cost.

## Comparing two versions

One command measures two versions of Hachi on the same questions and prints the paired differences:

```bash
uv run python -m benchmarks.longmemeval versions main my-branch --out results/
uv run python -m benchmarks.longmemeval versions main ../my-worktree --systems hachi plain --store messages --out results/
```

A version is a git revision of this repository, or a folder with `src/hachi`, which is read as it is, with its uncommitted changes.
The questions, the reader, and the judge come from the benchmark next to you, so they are the same for both versions.
`--systems` takes the names in the table above, except `none`, `full`, `evidence`, and `hachi-agent`.
`--repeats 0` compares recall only, without model calls, and `--offline` stops instead of calling a model.

What it takes depends on what is stored.
The times are from a loaded laptop, and the costs use the list prices of `claude-haiku-5-5`:

| `--store` | What it compares | Questions | Time per version | Cost per version |
|:--|:--|--:|:--|:--|
| `extracted` (default) | Everything Hachi puts in the prompt | 56, with 12 sessions | about 12 minutes; about 4 when extraction is unchanged | about $1.25; about $0.10 when extraction is unchanged |
| `messages` | How past messages are recalled | 251, with all sessions | 5 to 10 minutes | about $0.45 |

Saved memories and answers are used again when nothing changed for them, so a second comparison against the same version pays only for the new one.
`plain` has to embed every message, which adds up to 15 minutes over a whole half.

When you read the result:

- Tune on the `dev` half, which is the default.
  Score `--split heldout` once, when a change is finished: a half that people tune on stops being a fair test.
- A difference is real when its 95% interval leaves out 0.
  The last column is the smallest gain that the comparison would find four times out of five.
  With 56 questions and 3 repeats that is about 10 points, and with the 251 of the whole half about 5.
- Judge a single step by recall, and the whole change by answers.
  Recall gives the same result every time, while answers change from run to run.
- Scores compare with each other, not with published ones.
  The histories can be shorter, and the reader and the judge are smaller models.
- `compare` pairs two saved result files in the same way.

If a version changes how a finished turn is saved, `benchmarks/longmemeval/ingest.py` has to follow, because it calls the same functions as a turn.

## Results so far

These are from December 2026, on the `dev` half, with 3 repeats.

| Compared | Questions | Before | After | Difference | 95% interval |
|:--|--:|--:|--:|--:|:--|
| Recalling past messages: whole messages, then a few at length and the rest as excerpts | 251 | 0.721 | 0.792 | +0.070 | +0.037 to +0.105 |
| Past messages alone, then with the saved facts, the profile, and the digests | 56 | 0.851 | 0.869 | +0.018 | -0.048 to +0.089 |
| Past messages alone, then with the profile and the newest facts | 56 | 0.851 | 0.821 | -0.030 | -0.101 to +0.036 |

Read them with these limits:

- The lengths and counts of the excerpts were chosen on this same `dev` half, so the first gain may be too high.
  The `heldout` half hasn't been scored for them.
- The judge sometimes rejects a right answer, before and after a change.
  In a check of 64 answers it was too strict on 3 and too lenient on none.
  An AI agent graded those answers, not a person.
- The earlier recall, from facts and digests alone (`hachi-later`, 0.452), was measured only on the 56 questions with histories cut to 12 sessions.
  Don't compare that number with the 251-question results.
- The last two rows show no established difference in either direction.
  In those short histories the past messages almost always hold the answer already, so the rows can't show what saved facts add when a search misses.

## Checking the judge

`sheet` writes answers to grade by hand, half of them accepted by the judge and half rejected, without its verdicts.
Fill in `correct` on each line, and `check-judge` prints how often you and the judge disagree.
Do this again whenever the judge's model or prompts change.

## License

The dataset is [`longmemeval-cleaned`](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned), under the MIT license.
It is downloaded at a pinned version and checked against its SHA-256 hash, and it isn't in this repository.
The judge prompts in `benchmarks/longmemeval/answer.py` come from the authors' [LongMemEval](https://github.com/xiaowu0162/LongMemEval) repository, also under the MIT license.
