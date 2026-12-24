# ADR-0011: Record action receipts, verify outcomes, and undo reversible work

- Status: Accepted
- Date: 2026-12-24
- Deciders: Hachi maintainers
- Related: [receipt test plan](../receipts-test-plan.md), [receipts migration plan](../receipts-migration-plan.md), [ADR-0004](0004-durable-run-state-on-sqlite-job-substrate.md), [ADR-0006](0006-lock-the-tech-stack.md), [ADR-0009](0009-store-memory-in-sqlite.md), and the 2026-12-24 entry in [`DECISIONS.md`](../../DECISIONS.md)

## Context

Hachi records work by turn, not by action.
`SessionStore.log_interaction` writes one `interaction_log` row per completed turn in `sessions.db`.
That row holds the user input, the final answer, tool names, memory hits, model, and token cost.
`PendingApprovalRegistry` tracks approvals only while a request is unresolved, and `CheckpointManager` stores file snapshots that only `rollback_changes` can reach.
`TOOL_CALL_COMPLETED` carries a redacted preview of a tool result, not the state it changed.
No record says which target changed, what it held before and after, which policy and approval allowed it, what it cost, or whether outside state confirms the result.

The same gap reaches worker packs.
`pack.toml` declares `scopes`, `fs_paths`, `schedule_budget`, checksums, and an optional signature through `OgPackManifest`.
It does not declare the job inputs and outputs, the checks that prove an outcome, the offline tests that validate a worker, or its provenance.
`parse_pack_toml` ignores unknown keys, so a pack cannot yet ship verification or test declarations that older parsers reject or report.

The constraints for the design are fixed:

- Hachi is local-first and single-tenant.
- The engine stays synchronous, and asyncio belongs at the edges ([ADR-0007](0007-keep-the-engine-synchronous.md)).
- SQLite is the store for session and queue state ([ADR-0004](0004-durable-run-state-on-sqlite-job-substrate.md)), and the stack stays one tool per job ([ADR-0006](0006-lock-the-tech-stack.md)).
- Skills and packs are data, so verification and tests must be declarative and cannot run embedded code.
- Secrets and credentials never enter transcripts, events, logs, receipts, or exports.
- Receipts are not a second transcript and are never sent to the model automatically.
- The model's narration never counts as verification.

## Decision

We will define one versioned action receipt, one verification-check record, one undo-token record, and worker pack manifest version 2.
The contracts are additive to `sessions.db` and to `hachi.core.events`, and they ship in three steps: receipts v1 (WP-10), verification and undo (WP-20), and manifest v2 (WP-21).
The schemas below are the contract those steps implement.

### Receipt schema v1

A receipt is the durable record of one attempted side-effecting action.
Tools declare whether they are side-effecting, and every side-effecting tool call produces exactly one receipt, including calls that policy or approval denies.
Read-only tools do not produce receipts.

| Field | Type | Rule |
|:--|:--|:--|
| `schema_version` | integer | `1` for this contract. Readers reject other versions. |
| `receipt_id` | string | `rcpt_` plus a UUID4 hex value. |
| `created_at`, `updated_at` | string | ISO-8601 UTC timestamps. |
| `session_id`, `turn_id` | string or null | Link to the session and turn that requested the action. |
| `run_id`, `job_id`, `trace_id` | string or null | Link to a durable run, queued job, or trace when one exists. |
| `parent_receipt_id` | string or null | Delegating or enclosing action when one receipt causes another. |
| `duplicate_of_receipt_id` | string or null | Original receipt when an idempotency guard suppresses a repeat. |
| `undo_of_receipt_id` | string or null | Original receipt when this receipt records an undo attempt. |
| `actor` | enum | `user`, `agent`, `routine`, `channel`, or `system`. |
| `tool` | string | Registered tool name, such as `write_file` or `send_email`. |
| `operation` | string | Short action verb, such as `write`, `send`, `create`, `delete`, or `schedule`. |
| `target` | object | `kind`, `id`, `label`, and optional `canonical` locator after redaction. |
| `reason` | string | Bounded redacted explanation of why the action ran; at most 512 characters. |
| `input_hash` | string | SHA-256 of the canonical redacted input. Raw input is not stored here. |
| `idempotency_key` | string or null | Key from `IdempotencyGuard` or the ingress key when one applies. |
| `policy` | object | `decision` (`allowed`, `needs_approval`, `denied`), `summary`, and optional rule or tier. |
| `approval` | object or null | `request_id`, `operation`, `tool`, `target`, `reason`, `risk`, `expires_at`, `decision`, `scope`, `decided_at`, and redacted `rationale`. |
| `effect_status` | enum | `pending`, `succeeded`, `failed`, `denied`, `cancelled`, `duplicate_suppressed`, or `unknown`. |
| `result` | object or null | Bounded redacted `summary` and optional structured `error` with `code`, `message`, `retryable`, and `next_action`. |
| `before` | object or null | Redacted `StateSnapshot` captured before the action. |
| `after` | object or null | Redacted `StateSnapshot` captured after the action, with the same shape as `before`. |
| `evidence` | array | Redacted `EvidenceRef` values captured for the action, at most 16. |
| `verification` | object | `status`, `required`, `passed`, `failed`, `error`, and `check_ids` for linked checks. |
| `cost` | object or null | `model`, `modality`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, and `cost_usd`. |
| `undo` | object | `status`, optional `strategy`, `expires_at`, `token_id`, and `result_receipt_id`. |
| `redaction_version` | integer | Version of the redaction rules applied at capture. |

The approval object mirrors the event contract for `PermissionRequest`: request id, operation, tool, target, reason, risk, and expiry.
Its decision is `approve`, `allow_once`, `deny`, or `timeout`, and its scope is `once`, `session`, `target`, or a concrete expiry time.
An approval timeout is recorded as `deny` with a `timeout` reason, so the action stays denied.

A `StateSnapshot` has `kind`, `label`, `captured_at`, `exists`, `summary`, `sha256`, optional `artifact_ref`, optional redacted `fields`, and `truncated`.
Before and after snapshots use the same field names for the same target kind.
A snapshot is bounded to 4 KiB of canonical JSON, 32 fields, and four levels of nesting.
When a value exceeds the bound, `truncated` is true and the full local value stays in an artifact referenced by `sha256` and `artifact_ref`, not inline in the receipt.
File bodies, email bodies, message bodies, credentials, cookies, and private keys never enter `fields`.

An `EvidenceRef` has `evidence_id`, `kind`, `locator`, optional `label`, `captured_at`, `sha256`, `size_bytes`, `verified`, and `expires_at`.
The allowed kinds are `file`, `url`, `message`, `calendar_event`, `schedule`, `draft`, `command`, `log`, `screenshot`, and `fixture`.
The locator is a path, URL without userinfo or query secret, record id, or artifact reference.
Evidence points to proof; it does not embed credentials or unbounded content.

Receipts live in `sessions.db` in three additive tables: `receipts`, `verification_checks`, and `undo_tokens`.
`receipts` keeps query columns (`id`, `session_id`, `turn_id`, `created_at`, `updated_at`, `effect_status`, `verification_status`, `undo_status`, `tool`, `operation`) and a `payload_json` column holding the canonical Pydantic model.
The store validates on write and read, indexes `(session_id, created_at)`, `(turn_id)`, `(tool, created_at)`, `(effect_status)`, and `(created_at)`, and keeps receipts in the same file so existing backup and restore cover them.
Only status fields and linked check or undo results may change after insert; the action identity, policy, approval, before, after, and original target do not change.

Before dispatching a side-effecting tool, the loop reserves a `pending` receipt in a committed transaction.
After the tool returns, it updates the same row to `succeeded` or `failed`.
If receipt storage cannot reserve the row, the side-effecting action is refused with a typed error; a read-only call still runs.
On startup, a `pending` receipt whose process no longer owns it becomes `unknown`, which tells the user to check the target rather than retry an action with an uncertain effect.
An idempotency suppression writes a `duplicate_suppressed` receipt that points to the original receipt and performs no tool call.

### Privacy and export

Redaction happens before the receipt is written and again before any JSONL export.
`redact_structure` and `redact_secrets` from `hachi.core.security` scrub the reason, result, snapshots, evidence, error text, and nested fields.
Secret scanners catch known credential formats, and each tool declares sensitive input and result field names so values outside those patterns are still dropped.
Receipts never store raw credentials, authorization headers, cookies, session tokens, private keys, or full message and file bodies.
Undo token hashes, internal database paths, and owner token hashes are omitted from receipts, events, and JSONL export.

Receipt reads and exports use the same session ownership rule as transcripts.
The gateway serves receipts only to the authenticated owner and the TUI reads them locally.
A live event carries a bounded summary (ids, tool, target label, statuses), never the full payload.
JSONL export streams one receipt per line with its linked checks and undo status, uses the current redaction version, and writes no undo token material.
Receipts are retained with sessions by default, with a configurable retention setting and a cleanup path that removes expired rows and orphaned evidence.

### Verification contract

A verification check proves an outcome from outside the model.
It runs after the action through an existing read-only tool or connector path, under the same permission and credential resolution as any other read.
A check never performs a side effect; an operation that needs to change state is a separate action with its own receipt.

Each row in `verification_checks` has these fields:

| Field | Rule |
|:--|:--|
| `check_id` | `chk_` plus a UUID4 hex value. |
| `receipt_id` | Owning receipt. |
| `pack_id`, `check_name` | Source pack and manifest check id when the check came from a pack. |
| `kind` | `file_state`, `remote_readback`, `schedule_state`, `url_reachable`, `content_contains`, or `fixture_assert`. |
| `required` | Boolean; required checks decide whether the outcome is verified. |
| `status` | `pending`, `passed`, `failed`, `error`, or `skipped`. |
| `attempts`, `started_at`, `completed_at` | Execution metadata; retries stay bounded by the manifest. |
| `expectation`, `observation` | Bounded redacted values compared by the check; never trusted narration. |
| `failure_code`, `next_action` | Machine code and a plain next step when the check fails or errors. |
| `evidence` | Redacted evidence references captured by the check, at most 8. |

`passed` means the adapter observed the expected state and captured evidence or a deterministic fixture result.
`failed` means the adapter read state and the state did not match.
`error` means the read could not complete, such as a missing credential, timeout, or provider error; it never counts as a pass.
`skipped` applies only to optional checks or a dry run, and a skipped required check leaves the receipt's verification status `pending`.

The receipt's verification status is `not_required` when no checks are declared.
It is `pending` while a required check is unresolved, `failed` if any required check failed, `error` if no required check failed but one errored, and `passed` when every required check passed.
A succeeded action with a failed or errored check stays visible as unverified and reports the next action; it is not displayed as a verified outcome.
Verification results are idempotent reads, retry at most the manifest's `max_attempts` (default 1, maximum 3), and record each attempt summary.

### Undo contract

An undo token is a single-use capability for one reversible receipt.
A tool declares an undo strategy and supplies the preconditions for it; the store issues a random 256-bit token, returns it once to the owning surface, and stores only its SHA-256 hash in `undo_tokens`.

Each `undo_tokens` row has `undo_token_id`, `receipt_id`, `token_hash`, `strategy`, `state`, `expires_at`, `preconditions_json`, `attempts`, `created_at`, `consumed_at`, `result_receipt_id`, and `reason`.
The states are `available`, `in_progress`, `done`, `failed`, `expired`, and `conflict`.
The default expiry is 24 hours, and a tool may set a shorter limit up to a maximum of 7 days.
An owner can rotate an available token through an authenticated endpoint; rotation replaces the hash and makes the old token invalid.

The first supporting strategies are:

- `restore_file`: restore a checkpoint from `CheckpointManager` for a file overwrite, only when the current SHA-256 matches the recorded `after` hash.
- `delete_created_file`: remove a file created by the action, only when its SHA-256 matches the recorded `after` hash.
- `move_file_back`: move a file back for a recorded move, only when the destination hash matches and the original path is free.
- `cancel_schedule`: cancel a schedule created by the action, only when its stored definition hash matches.
- `remove_draft`: remove a draft created by the action, only when the provider confirms the draft id and content hash.
- `delete_created_event`: delete a calendar event created by the action, only when the event id and content hash match.

Actions without a declared strategy, or without a usable before or after snapshot, get `undo.status = unsupported` and a plain reason.
An undo request requires the matching receipt, token, and owner authentication.
Consuming a token is one SQLite transaction that moves it from `available` to `in_progress`; a second request sees no available token and cannot run the undo twice.
Before changing anything, the undo runs its precondition checks.
A mismatch sets `conflict` and makes no change.
A failure after execution sets `failed` and records the resulting state.
Undo is itself a side-effecting action, so it emits a new receipt with `undo_of_receipt_id` set to the original receipt and passes through the current permission gate.
The original receipt changes to `undo.status = done` only after the undo receipt succeeds and its readback check passes.
An expired, consumed, failed, or conflicting token never silently retries; the user sees the state and next action.

### Failure states

| State | Meaning | Next action |
|:--|:--|:--|
| `denied` | Policy or approval refused the action before the tool ran. | Change policy or ask again with an allowed scope. |
| `cancelled` | The turn stopped before the tool ran. | Retry from a new turn if still wanted. |
| `duplicate_suppressed` | The idempotency guard blocked a repeat. | Point to the original receipt. |
| `failed` | The tool returned an error or raised. | Show the structured error and retry only when `retryable`. |
| `unknown` | The process ended while the action was pending. | Inspect the target before any retry; never auto-retry. |
| `verification failed` | The action ran but the outside state did not match. | Show the failed check, observation, and next action; do not mark the job done. |
| `verification error` | The check could not observe state. | Fix the check access problem and rerun the read-only check. |
| `undo conflict` | The target changed after the action. | Leave state unchanged and let the user inspect the drift. |
| `undo failed` | The undo ran and did not restore the expected state. | Record the undo receipt and surface its failed check. |

A missing receipt database blocks new side-effecting actions instead of allowing an unrecorded effect.
A dry run records planned receipts with `effect_status = cancelled` and a dry-run reason, performs no tool call, and can run verification only against fixtures.

### Event taxonomy

Three canonical runtime event names join `src/hachi/core/events/_taxonomy.py` and the public exports of `hachi.core.events`:

- `RECEIPT_RECORDED = "receipt.recorded"` fires after a receipt commit and carries `receipt_id`, `session_id`, `turn_id`, `tool`, `effect_status`, `verification_status`, and `undo_status`.
- `VERIFICATION_COMPLETED = "verification.completed"` fires after a check reaches a terminal status and carries `receipt_id`, `check_id`, `status`, and `evidence_count`.
- `UNDO_COMPLETED = "undo.completed"` fires after an undo attempt finishes and carries `receipt_id`, `undo_receipt_id`, and `status`.

All payloads are redacted summaries.
Existing `tool.call.*` and `permission.*` events keep their names and payload keys.

### Worker pack manifest v2

`pack.toml` gains an optional `manifest_version`, defaulting to `1` when absent.
Version 2 keeps `id`, `semver`, `min_agent_version`, `description`, `author`, `scopes`, `fs_paths`, `sha256s`, and `signature`, and adds declarative job, verification, test, budget, and provenance blocks.
Version 1 manifests continue to parse and install without change.

| Block | Fields | Rule |
|:--|:--|:--|
| `inputs` | `id`, `type`, `required`, `description`, optional `default`, `choices` | Types are `string`, `integer`, `boolean`, `url`, `file`, and `choice`. Ids are unique. |
| `outputs` | `id`, `type`, `required`, `description` | Types are `report`, `file`, `message`, `record`, and `boolean`. Ids are unique. |
| `verification` | `id`, `description`, `kind`, `required`, `expectation`, `max_attempts`, `timeout_seconds` | Uses the check kinds above; no inline code. Required defaults to true. |
| `tests` | `id`, `description`, `fixture`, `expect` | `fixture` names a bundled JSON case; `expect` maps check ids to `passed` or `failed`. |
| `budgets` | `max_runs_per_day`, `max_cost_per_run`, `max_tool_calls_per_run`, `max_side_effects_per_run` | Zero means inherit the run default; v2 replaces `schedule_budget`. |
| `provenance` | `publisher`, `license`, `source_url`, `created_at` | Publisher and SPDX license are required; URLs are validated. |

A v2 pack lists every distributed file except `pack.toml` in `sha256s`.
Validation rejects unknown keys, unknown scope tokens, duplicate ids, missing fixtures, bad checksum syntax, and checksum mismatches.
Unknown scopes are rejected after the built-in scope table covers the five shipped packs.
Scope widening on update still renders the consent diff and requires explicit confirmation.
The offline `pack validate` command checks structure and checksums without side effects, and `pack test` runs the fixture cases through read-only adapters and fixture stubs with no network or live writes.
`signature` remains optional and validates when a signature verifier is configured; a present malformed signature is rejected.

## Alternatives considered

1. Extend `interaction_log` with per-action JSON.
   Rejected because it mixes eval transcripts with audit state, cannot reserve pending intent before a crash, and makes per-action queries and retention harder.
2. Write receipts only to an append-only JSONL file.
   Rejected because atomic undo-token consumption, status updates, and indexed timeline reads need transactions, and a second store would miss the existing `sessions.db` backup path.
3. Accept receipt summaries produced by the model.
   Rejected because receipt fields are factual engine records; model text is untrusted, can omit changes, and cannot verify its own outcome.
4. Reuse runtime events as the durable receipt store.
   Rejected because events are bounded previews for live surfaces and the in-memory read model, not queryable before-and-after records with verification and undo state.
5. Let packs provide verification scripts or executable tests.
   Rejected because `.og` packs stay data; code execution would widen scopes, need a sandbox, and break the install consent model.
6. Build verification and undo on a new workflow engine.
   Rejected because SQLite, the job queue, `CheckpointManager`, and the existing turn and session ids already hold the needed state; a new engine adds a dependency and a second lifecycle.

## Consequences

Positive: every side-effecting action has a durable, queryable receipt with target, before and after state, policy, approval, cost, and result.
Outcomes can be checked from outside the model, and reversible actions can be undone safely with one-time tokens and drift checks.
Worker packs can declare their job, checks, offline tests, budgets, and provenance without code execution.
The existing event stream, approval flow, checkpoint store, and SQLite backup path are reused.

Negative / cost: the loop gains a pre-dispatch write and status updates for every side-effecting call, and `sessions.db` grows with receipts and check rows.
Every side-effecting tool needs a metadata declaration and either an undo strategy or an explicit unsupported reason.
Receipt redaction and export need their own tests, and pack v2 adds migration work for the five shipped packs.
The `unknown` state requires a user-facing reconciliation path instead of automatic retry.

Reversibility: medium.
The three tables, event constants, and manifest version are additive, so older readers and installed v1 packs keep working.
Once receipts become the audit record for actions, removing them would lose that history; the store and serializer interfaces are the seam if storage moves later.

See the linked [receipt test plan](../receipts-test-plan.md) and [receipts migration plan](../receipts-migration-plan.md) for the verification steps and rollout order.
