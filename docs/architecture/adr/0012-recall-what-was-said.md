# ADR-0012: Recall what was said, for the current message

- Status: Proposed
- Date: 2026-12-23
- Deciders: Hachi maintainers
- Related: [ADR-0009](0009-store-memory-in-sqlite.md), [ADR-0010](0010-remove-chromadb.md), the 2026-06-28 and 2026-12-23 entries in [`DECISIONS.md`](../../DECISIONS.md), BB-24, BB-1363 to BB-1365

## Context

Hachi's memory held only what a model had extracted: short facts, and a digest per session.
What the model left out was gone from memory, although `sessions.db` still held the conversation word for word.
Published comparisons on LongMemEval found the same loss: search over the original messages answered 67.4% of the questions, and search over extracted facts 45.4%, with the same pipeline.

From the second message of a session on, recall answered the previous message.
The 2026-06-28 decision accepted that, because reading ChromaDB slowed the start of a turn, and it asked to wait for a real complaint before changing it (BB-24).
ADR-0010 removed ChromaDB since.
A search now takes about 25 ms with 100,000 messages stored, on a busy laptop.

Recalled facts had no date, so the model couldn't tell an old address from a new one.
Keyword search dropped every letter outside ASCII, so a fact in Hindi or Tamil was never found by its words.

## Decision

1. We will search the original messages of every session, and keep the extracted facts beside them.
   `src/hachi/core/sessions/_turn_search.py` keeps an FTS5 index in `sessions.db`, which triggers update in the same transaction as the message.
   A deleted session leaves the index at once, whichever process deletes it.
2. We will recall for the message the user just sent.
   The background search after each turn stays: it embeds new facts ahead of time, and its result stands in when the search for the current message fails.
3. We will show up to 5 facts and 50 messages, within about 3,000 tokens, sorted by date, each with its date and who said it (`src/hachi/core/memory/_recall.py`).
   The best three are shown at length and the others as short excerpts, and an answer counts for less than what the user said.
   Up to `memory.episodic_top_k` session digests follow while there is room, because they also cover the start and the tools of sessions that no message matches.
4. We will treat recalled text as a record and not as an instruction.
   The memory guard checks each message when it is recalled, and secrets are hidden.
   A message is recalled only when a person typed it in the command line, the terminal UI, or the web UI.
   A message from a channel, an app that uses the OpenAI-compatible API, a schedule, or a resumed task isn't, because someone else can have written it.
   An answer is recalled only when its session had no such message, no attached file, and no use of a tool that brings in outside text, by then.
   Web pages, files, and emails are such text, and so is the text of a file attached to the user's own message, which is cut from it.
   The tools that bring in none are listed by name, so a new tool is left out until someone adds it.
   The same rules decide what a session digest holds.
   Facts are extracted only from what the user typed, never from an answer.
5. We will split words the same way everywhere, with one tokenizer for all scripts (`src/hachi/core/storage/_full_text.py`).

## Alternatives considered

1. Extract more facts, or better ones.
   Rejected as the only measure: a fact that was never extracted can't be recalled, and extraction needs a model call for each turn.
2. Copy the messages into `memory_index.db`.
   Rejected because the copy would need its own code for new, unsaved, and deleted messages, and a deleted conversation could stay in it.
3. Run the second search only when the topic changes, as BB-24 suggested.
   Rejected because it adds a threshold to tune, and the search no longer costs enough to avoid.
4. Recall every answer and label those that used outside text.
   Rejected for automatic recall, because a label doesn't stop a model from following planted text.
   `core_search_sessions` still finds those answers when the agent looks for them.

## Consequences

Positive: what the user said can be recalled even when no fact was saved, with any model provider and without a download.
Deleting a conversation removes its text from the index and from the interaction log.

On 56 LongMemEval questions that were kept apart from development, asked three times each with Claude Haiku 5.5, Hachi answered 0.833 right, and 0.583 before this change (95% interval of the difference: 0.137 to 0.357).
A plain keyword search over the same conversations, with the same model, reached 0.726.
Facts, changed facts, dates, and questions across several sessions gained most of it.
For questions whose answer was never said, the score went from 1.00 to 0.88, which is within the noise of so few questions.

Negative / cost: each turn's prompt grows by up to about 3,000 tokens when past messages match.
In that test, a prompt had 6,117 tokens on average, and 3,353 before.
Answers from sessions that used the web, files, or connected services aren't recalled, and facts that only an answer stated aren't saved.
The agent has to search for them.
Digests and facts that an older version saved can still hold planted text.
What the user writes to Hachi through a channel such as Telegram isn't recalled or read for facts on its own either, because Hachi doesn't know which sender is the user.
Languages written without spaces, such as Chinese, Japanese, and Thai, are searched by pieces of 2 or 3 characters (BB-401).
The first start after the update builds the index, which took 3 seconds for 100,000 messages.

Reversibility: high.
The index and its triggers can be dropped without touching a message, and `recall_for_message` is the one place that decides what a turn recalls.
