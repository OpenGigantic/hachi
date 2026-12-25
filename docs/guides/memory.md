# Memory architecture

This guide covers how Hachi remembers things across turns and sessions, what gets written, how recall works, and the retrieval-quality controls.

## Three layers

| Layer | Store | Lifetime | Code |
|---|---|---|---|
| Active context | in-process message history | current session, compacted | `core/memory/_session.py` (`MemoryManager`) |
| Past conversations | SQLite transcript (`sessions.db`), searchable word for word | until you delete the session | `core/sessions/` |
| Long-term memory | `.og` memory files, with a SQLite index beside them | durable, long-lived facts | `core/memory/` |

Long-term memory lives in the `.og` memory files under the memory folder (`hachi doctor` shows where):

- `profile.og`: stable facts about the user.
- `agent.og`: directives about the agent's own behavior.
- `core_memory.og` and the other files: workspace and task facts.
- `journal/<session>.og`: one episode per past session.

The files are the source of truth ([ADR-0009](../architecture/adr/0009-store-memory-in-sqlite.md)): people can read, edit, back up, and sync them.
`memory_index.db` in the state folder holds the keyword index, and on `sqlite` the vectors, and rebuilds from the files, so deleting it loses nothing.
`memory_records.db` beside it keeps what isn't a memory: the writes the memory guard blocked and the log of delegated tasks.
`hachi backup` copies the memory files and the records, and leaves the index out.

## Backends

`memory.backend` in `settings.toml` chooses how Hachi searches long-term memory:

- `sqlite`, the default: keyword and vector search over the memory files.
  Vectors come from `sqlite-vec`, and text is embedded with `all-MiniLM-L6-v2` on ONNX Runtime.
  The model files, about 90 MB, are downloaded from Hugging Face at a pinned revision and checked against their SHA-256 hashes.
  They stay in Hachi's cache folder and download only after you run `hachi memory download-model` or set `memory.allow_embedding_download = true`.
  Until then, `sqlite` keeps keyword search without a download.
- `fts5_only`: keyword search over the memory files.
- `in_memory`: a list in the process, for tests; nothing is kept.

Setting `memory.enable_semantic_memory = false` turns `sqlite` into keyword-only memory, as `fts5_only`, and the embedding model is never downloaded.

`sqlite` needs the optional `memory` extra:

```bash
pip install 'hachi-og[memory]'   # or, from a clone: uv sync --extra memory
```

Without it, `sqlite` falls back to `fts5_only`.
It also falls back when Python's `sqlite3` module can't load extensions, as with the python.org installer for macOS.
A Python that uv installs (`uv python install 3.11`) can load them on Linux, macOS, and Windows.
Hachi logs a warning at startup, and `hachi doctor` shows the backend in use as `memory_backend`.

## Writing

Every write goes through the memory guard first; a blocked one is kept in `memory_records.db`, never in the memory files or their index, so recall can't find it.

1. Auto-sync: after every turn, the session queues a durable `extract_fact` job (`core/runtime/job_handlers.py`) with what you typed.
   Answers, attached files, and messages from a channel, an app, or a schedule are never read for facts, because text planted there would come back as something you said.
   The job asks the model for typed nodes (facts, preferences, rules, and so on) and writes them to the memory files through `MemoryWriter`, which refreshes the index so the next turn can recall them.
   The model is the one in `[provider]`, or the one you name for `compaction` in [`[routing.capabilities]`](configuration.md#routing).
   Very short messages are skipped, and `_is_substantive_fact` drops extracted facts that are trivial, such as "ok" or "thanks".
   Each fact names its conversation in an `evidence` edge, and each message that taught it in a `said_in` edge.
   A job that fails is tried again for about three hours, and then `hachi jobs dead-letter` lists it.
   The model is told the day of the message, so "last month" is saved as a date.
   It marks the few facts that matter in most conversations, such as your home, job, close family, health, and diet, and `MemoryWriter` keeps the mark in an `always` edge.
2. Tools: `core_save_memory` saves workspace facts, and `core_save_user_profile` saves profile facts, through the session's memory provider.
   `/remember` and `POST /memory/facts` do the same.
3. Episodes: when a session ends, its turns are digested into an episode in `journal/<session>.og`.
   What isn't recalled on its own (see [Reading and recall](#reading-and-recall)) shows as `[not kept]` in it.
   If Hachi was killed before that, the next start does it.

A node whose name is already in its file gets the new text.
Each profile holds at most 200 facts that someone asked to save; a save past that is refused, so the agent has to remove one first.
Facts that Hachi saves on its own from chats don't count.
One process at a time changes the memory files, with a lock beside the memory folder.

A fact that stopped being true can stay in its file as history:

```text
::node[user-city]
->[:role=preference]
->[:valid_until=2026-06-02T10:15:00Z]
::dense
The user lives in Pune.
```

After that time, recall, the session snapshot, the Memory screen, and the limit of 200 leave the fact out.
A date without a time ends at midnight UTC, at the start of that day.
A fact that took its place names it in a `supersedes` edge.
You can add `valid_until` by hand, and `MemoryWriter.replace_node` writes both edges.

## Reading and recall

- Per-turn recall ([ADR-0012](../architecture/adr/0012-recall-what-was-said.md)): the message you just sent is searched for in the memory files and in every past conversation.
  Up to 5 facts and 50 messages, most of them as short excerpts, go into the per-turn (non-cached) system block, sorted by date, each with its date and who said it.
  A long message is cut to the part that matches, and messages still in the conversation aren't repeated.
  `memory.graph_recall` adds a short graph-expanded section.
- What isn't recalled on its own, because planted text could come back that way:
  - text the memory guard flags, and the text of an attached file
  - messages from a channel, an app that uses the API, a schedule, or a resumed task
  - answers from a conversation that had held any of those, or had used the web, a file, or a connected service, by then

  The agent can still find them with `core_search_sessions`.
- History search: the agent calls `core_search_sessions` when you ask about something from an earlier conversation.
  It searches by words, by days (`since` and `until`, in your time zone), or both.
  Days without words list what you said in that time.
  Messages that can repeat text from outside come last, in a block that is labeled as data.
- A deleted conversation is gone from recall at once (see [Forgetting](#forgetting)).
- Up to `memory.episodic_top_k` past-session episodes follow while there is room.
- Session snapshot: 25 facts about you, 25 directives from `agent.og`, and the eight newest other facts, newest first, go into the session-stable, prefix-cached system block.
  The facts about you start with up to 10 that have an `always` edge, from any memory file.
  Then come those from `profile.og` that someone asked to save, and then those from chats.
  Each has its date, so the newer of two facts that disagree is clear.
  `core/memory/_snapshot.py` builds it and drops any fact the memory guard flags, since the files can be edited by hand.
- The Memory screen (`GET /memory`) lists three groups, through `core/memory/_listing.py`: about you, about Hachi, and the workspace, with the blocked writes from `memory_records.db`.
- The delegation log keeps each task a sub-agent ran, with its role, status, and result; the sub-agent reports (`GET /subagents/reports`) list the newest entries.

## Forgetting

`core/runtime/forgetting.py` is the one place that forgets, for the agent's tools, the command line, and the API.
What you make Hachi forget is overwritten in Hachi's own files on this computer, and their write-ahead logs are emptied.

- Forget a fact: ask Hachi to, use the Memory screen, or run `hachi memory forget <id>`.
  Ids look like `profile:pref-1a2b3c` or `core_memory:fact-1a2b3c`.
  The fact goes with its older versions, and so do the jobs that hold it.
  A fact from the same messages that says the same in the same words goes too.
  Every other fact stays, and the answer lists those from the same messages and those from other messages that have the same words.
  Hachi also stops using the messages that taught it, and other messages and answers that say the same: no recall or search finds them, and the digests of their conversations are written again without them.
  You can still read them in the conversation.
  If no fact says what you want forgotten, Hachi lists the messages that say it, and stops using those that you mean.
  It deletes only by an ID, so words that also fit something else change nothing.
  `core/sessions/_repeats.py` finds the ones that say the same by the fact's rare words, so it can miss one or take one too many.
- Erase those messages: turn on the option when you delete the fact on the Memory screen, run `hachi memory erase-forgotten`, which lists them and asks first, or use `GET` and `DELETE /memory/forgotten`.
  This replaces their text, and that of the answers to them, with a note that it was erased.
  The tasks that those messages gave to sub-agents go too, with what Hachi learned from the answers.
  A fact that a sub-agent found in version 0.4.0 stays, because Hachi doesn't know which message led to it; delete it on the Memory screen.
  A task that waits still goes on, but Hachi no longer keeps the reason why it waits.
  `hachi memory forget <id> --erase` erases only the messages that taught the fact.
  Only a person can do this, not the agent.
- Delete a conversation: use the web UI, `hachi session delete <id>`, or `hachi session clean`.
  Its messages go, with its digest, its jobs, its paused runs, and the tasks it gave to sub-agents.
  The facts that Hachi learned from it stay, unless you turn on the option in the web UI or add `--with-facts`.
  A fact that another conversation taught too always stays.

To see which messages taught a fact, choose "Why Hachi knows this" on the Memory screen.
`GET /memory/facts/{id}/sources` returns them, and `GET /sessions/{id}/facts` the facts that only one conversation taught.
Facts saved by an older version name only their conversation, so their messages aren't known.

Forgetting can't reach copies outside those files: backups, the `.damaged-*` copies of a broken database, logs, files and schedules that Hachi wrote for you, and what the model provider or a chat app received.
A conversation that is open keeps what was said in it until you start a new one.
If you tell Hachi the same thing again, it learns it again.

### Retrieval-quality controls

On `sqlite`, vector results come first, closest first, and keyword results fill the places left.
Vector results whose cosine distance exceeds `memory.recall_distance_max` (default 0.85, range `[0, 2]`) are dropped, so a message with no good match doesn't pull in unrelated facts:

```toml
[memory]
recall_distance_max = 0.85      # lower = stricter; null = disable the filter
episodic_top_k = 3              # past-session episodes per turn; 0 turns them off
```

The [memory recall benchmark](../reference/memory-benchmark.md) measures recall on a fixed corpus of facts and questions.

## Remaining follow-ups

- Skip paraphrased duplicates at write time, by cosine similarity.
- Bound the delegation log.
- Nothing runs the gardener (`core/memory/_gardener.py`), which would merge duplicates across files.
