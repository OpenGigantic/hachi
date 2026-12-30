# Receipts, verification, and worker pack migration plan

This plan rolls out [ADR-0011](adr/0011-action-receipts-verification-undo-worker-pack-v2.md) without breaking existing sessions, backups, installed packs, or event subscribers.
Every step is additive and lands behind its own pull request and tests.

## Step 1: taxonomy and schema

1. Add `RECEIPT_RECORDED`, `VERIFICATION_COMPLETED`, and `UNDO_COMPLETED` to `src/hachi/core/events/_taxonomy.py` and the exports of `hachi.core.events`.
   Existing event names and payload keys stay unchanged.
2. Add Pydantic models for receipts, snapshots, evidence, verification checks, undo tokens, and pack manifest v2 in the package that owns each domain.
3. Add the `receipts`, `verification_checks`, and `undo_tokens` tables to `SessionStore` with additive `CREATE TABLE IF NOT EXISTS` and `apply_migrations` calls.
   Existing `sessions.db` files gain the tables on next open, and existing rows are not rewritten.
4. Keep `interaction_log` as the per-turn eval record.
   Link new receipts to a turn with `session_id` and `turn_id`; do not copy old `interaction_log` rows into receipts because they lack before, after, evidence, and policy facts.

## Step 2: receipts v1 (WP-10)

1. Add a side-effect declaration to tool registration for every mutating tool.
   The inventory test fails until each declared tool has receipt coverage.
2. Wrap side-effecting dispatch in the loop with a committed `pending` receipt, then update its result and status.
   Reservation failure blocks the tool call before execution.
3. Reuse `IdempotencyGuard` for duplicate suppression and link the new receipt to the original receipt.
4. Add the receipt read and JSONL export routes under the versioned gateway API and the TUI audit timeline.
   Both use the session ownership check and the shared redaction path.
5. Add a startup reconciliation pass that moves expired `pending` receipts to `unknown` and surfaces them for inspection.
6. Add configurable receipt retention and cleanup beside the existing interaction-log cleanup.
7. Confirm that backup, restore, and `hachi doctor` include the new tables in `sessions.db`.

Rollback for step 2 is removing the loop wrapper and routes.
Existing `interaction_log` and tool behavior remain, and the additive tables can stay unused until a later release.

## Step 3: verification and undo (WP-20)

1. Add the verification runner and read-only adapter interface for `file_state`, `remote_readback`, `schedule_state`, `url_reachable`, `content_contains`, and `fixture_assert`.
   Each adapter reads through the current permission and credential layers and records evidence.
2. Add verification result aggregation on the receipt and emit `VERIFICATION_COMPLETED` after the committed status.
3. Add undo strategies for files through `CheckpointManager` and for created schedules, drafts, and calendar events through existing connector readback calls.
   Add the `undo_tokens` write, rotation, expiry, and atomic consume methods.
4. Run undo through the normal action path so it passes the permission gate and writes its own receipt with `undo_of_receipt_id`.
5. Add receipt and undo read models to the gateway and both UI surfaces.
   Show failed and errored checks as unverified, never as passed.
6. Add the deterministic eval cases listed in the [receipt test plan](receipts-test-plan.md).

Rollback for step 3 is disabling new check emission and undo routes.
Receipts without checks keep `not_required`, and tokens already issued do not grant any route once the route is removed.

## Step 4: worker pack manifest v2 (WP-21)

1. Extend `OgPackManifest` and `parse_pack_toml` with `manifest_version`, defaulting to `1`.
   Version 1 parsing and installed pack directories remain unchanged.
2. Add strict v2 validation for inputs, outputs, verification, tests, budgets, provenance, scope ids, and checksums.
   Add missing descriptions for shipped scope tokens before enabling unknown-scope rejection.
3. Update the five shipped `pack.toml` files to `manifest_version = 2` with inputs, outputs, verification checks, offline fixtures, `[budgets]`, and license provenance.
4. Update `pack validate` and `pack test` to verify checksums and run fixtures with fake connectors and zero side effects.
5. Keep `signature` optional and validate it when a verifier is configured.
   Reject a malformed signature value now; signature enforcement policy can tighten in a later ADR.
6. Update pack install and consent sheets to display the manifest version, verification checks, and test status.
   Scope widening still requires the existing confirmation diff.

Rollback for step 4 is restoring the manifest version default and using the previous parser.
Because v2 is opt-in by the `manifest_version` field, a v1 pack remains installable without changes.

## Compatibility and data policy

- Receipt schema version `1` is the compatibility boundary.
  Adding optional fields within version 1 requires readers to ignore unknown fields; changing required fields or semantics requires version 2 and an export migration.
- Gateway response changes are additive under `/api/v1`.
  Existing receipt routes add fields without renaming or removing keys.
- Existing runtime event subscribers see no renamed events.
  New events are optional subscriptions.
- Existing session transcripts, interaction-log rows, approvals in memory, and checkpoint files stay as they are.
  Memory of a past action that has no receipt is not invented.
- Secrets are never backfilled into receipts.
  Redaction applies to every new row and every export, including rows written under an older redaction version.

## Verification and release order

1. Land taxonomy and schema tests first so later steps compile against locked field names.
2. Land WP-10 receipts v1 and run the full suite, focused receipt tests, and the update of the product test guide.
3. Land WP-20 verification and undo after WP-10 is on `main`.
4. Land WP-21 manifest v2 with all five bundled packs updated in the same pull request.
5. Record the final gate duration, test counts, and eval counts in the baseline page when Phase 0 and Phase 1 steps close.
