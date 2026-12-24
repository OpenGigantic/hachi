# Receipt, verification, and worker pack test plan

This plan covers [ADR-0011](adr/0011-action-receipts-verification-undo-worker-pack-v2.md).
It names the checks that make the receipt, verification, undo, and worker pack v2 contracts enforceable.
Tests use public store, loop, gateway, CLI, and pack APIs and fake only the network, providers, clock, filesystem roots, and OS keyring.

## Contract and schema tests

- Round-trip a valid `Receipt` schema v1 record through the Pydantic model and `sessions.db`.
- Reject a missing required field, an unknown `schema_version`, an invalid enum value, and a nested field over its size or depth bound.
- Keep `before` and `after` snapshots in the same shape for each target kind, and mark a truncated snapshot with its artifact hash.
- Keep `schema_version = 1` stable when optional fields are added; a reader rejects version `2`.
- Verify `receipt_id`, `check_id`, and `undo_token_id` prefixes and uniqueness.
- Verify the additive migration creates all three tables, indexes, and columns on a fresh database and on a database from before this change.

## Receipt emission tests

- Enumerate every registered tool with a side-effecting declaration and run each one with a fake transport.
- Fail when a newly registered side-effecting tool has no receipt test and no explicit entry in the tool inventory.
- Assert every succeeded, failed, denied, cancelled, duplicate-suppressed, and dry-run action yields one receipt with the expected `effect_status`.
- Assert a read-only tool such as `read_file` yields no receipt.
- Assert the loop writes the `pending` receipt before the tool function is called and updates it after the result.
- Assert a failed receipt write blocks the side-effecting tool and returns a typed `HachiError`; a read-only call still succeeds.
- Simulate a process stop while a receipt is `pending`; on restart assert it becomes `unknown` and no tool retry runs.
- Assert a repeated `IdempotencyGuard` call creates one `duplicate_suppressed` receipt linked to the original and performs one effect.

## Policy and approval record tests

- Record an allowed policy decision, a denied policy decision, an approval grant, an `allow_once` grant, and a denial in the receipt.
- Record approval metadata with request id, operation, tool, target, reason, risk, expiry, decision, scope, and rationale.
- Let an approval request expire; assert the receipt records a timeout denial and the tool does not run.
- Assert a timeout denial and a user denial survive gateway restart as receipt rows.

## Privacy and export tests

- Put a credential in tool input, result text, a before snapshot, an after snapshot, an evidence locator, an error message, and a log line.
- Assert the value is absent from `sessions.db`, the JSONL export, runtime events, SSE output, and TUI read models.
- Assert the reason, summary, snapshot, and evidence size limits are enforced and the truncation flag is set.
- Assert JSONL export contains one receipt per line, includes linked verification checks, omits undo token hashes and owner hashes, and re-redacts at the current redaction version.
- Assert a non-owner gateway token cannot list, read, export, or undo another owner's receipts.

## Verification tests

- Run each check kind against a fixture adapter and assert `passed`, `failed`, and `error` are distinct.
- Assert a failed state comparison records the observed and expected values, a failure code, and a next action.
- Assert a provider timeout or missing credential records `error`, not `passed`.
- Assert a skipped required check leaves the receipt verification status `pending`.
- Assert a receipt with one failed required check and one passed check reports `failed`.
- Assert verification adapters cannot call a mutating tool and are limited to read operations.
- Assert every new check call is an idempotent read and retries stop at `max_attempts`.
- Assert `verification.completed` fires only after the check row reaches a terminal state and the payload is redacted.

## Undo tests

- Create, overwrite, and move a file through tools, then undo each action and compare bytes and SHA-256 values with the before snapshot.
- Create a schedule, draft, and calendar event through fake connectors, undo each one, and assert the readback check reports it gone.
- Change the target after an action and assert undo returns `conflict` with no write.
- Consume the same undo token twice concurrently; assert one undo receipt and one external change.
- Let an undo token expire and assert no undo runs.
- Rotate an undo token and assert the old token is rejected.
- Assert undo is denied by the current permission gate when policy refuses it.
- Assert a failed undo writes its own receipt linked by `undo_of_receipt_id` and leaves the original undo status not `done`.
- Assert an action without a strategy reports `unsupported` and exposes no token.

## Worker pack manifest v2 tests

- Parse and validate each of the five shipped packs as manifest version 2.
- Reject an unknown key, duplicate input or check id, unknown scope token, unknown check kind, missing fixture, bad checksum, and checksum mismatch.
- Assert a v1 manifest still parses and installs with its `schedule_budget`.
- Assert an update that widens scopes renders the consent diff and requires confirmation.
- Run `pack validate` with no side effects and `pack test` with fixture adapters, no network, and no live writes.
- Assert a malformed `signature` fails validation, and a configured verifier rejects a bad signature.
- Add one negative fixture per reference worker: wrong label, missing draft, unresolved citation, mismatched receipt amount, and missing report.

## Event and surface tests

- Assert `RECEIPT_RECORDED`, `VERIFICATION_COMPLETED`, and `UNDO_COMPLETED` are exported from `hachi.core.events`.
- Assert each event fires after its database commit and carries no full receipt payload or secret.
- Assert the web receipt timeline and TUI audit view show before and after values, verification status, undo state, and next actions without color-only status.
- Assert a reload reads receipts from `sessions.db` and shows the same timeline.

## Evaluation and gate coverage

- Add deterministic eval cases for receipt coverage, denied approval, duplicate suppression, failed verification, undo conflict, and crash recovery.
- Keep existing `hachi eval run`, memory benchmark, and full pytest suite green after each step.
- Run the full preflight gate and record the test counts, eval counts, and gate duration before WP-10, WP-20, and WP-21 close.

## Exit criteria by work package

- WP-10 passes schema, migration, emission, privacy, export, event, and restart tests.
- WP-20 passes verification, undo, drift, expiry, permission, and readback tests.
- WP-21 passes manifest v2 validation, checksum, scope widening, offline pack tests, and five-pack tests.
