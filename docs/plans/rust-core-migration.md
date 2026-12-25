# Rust core migration proposal

Status: Draft for maintainer review, not an accepted architecture decision.
The code references were checked against `64d83bd9` on upstream `main`.
Record the exact revision of each baseline run.

## What to borrow

[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md) uses Cordis to compose plugins that provide services, declare dependencies, and clean up their registrations when unloaded.
Even its agent loop and session log are replaceable through configuration.
Hachi should borrow typed service boundaries, explicit composition, and owned lifecycles.
A service can have interchangeable implementations without being dynamically loaded, deployed separately, or open to third-party replacement.
Use a modular monolith with first-party adapters selected by the host, not a generic service registry or a plugin loader.

The first goal is to make turn decisions runnable outside Python with the same observable behavior.
If the goal is lower latency, better startup, or lower memory use, measure the relevant workload before promising a gain.
The checked-in [product baseline](../../benchmarks/PRODUCT_BASELINE.json) reports a 0.419-second median for a local stub turn on an earlier macOS build and does not measure live time to first token.
It neither identifies a Python bottleneck nor predicts a Rust speedup.
If a fully Python-free Hachi is the goal, agree on that separately: the migration below replaces the decision engine, not the Python host.

## What can vary and who owns it

Hachi already has seams to build on: `BaseLLMClient` for providers, `ConversationMemory` for the loop's memory access, and `BootDeps` for tool registration.
`AgentSession.chat` serializes turns, while `ExecutionLoop.run` still mixes model calls, tool dispatch, budgets, streaming, and writes.
It accepts a frozen `TurnContext` but also keeps turn-specific fields on the loop instance, such as the active tool groups and current model client.
Move state into an owned turn value as each decision moves rather than copying those fields into a shared Rust object.

| Area | Migration rule |
|---|---|
| Turn decisions | The host selects the Python or Rust implementation at session admission. The selected engine owns only its turn state and returns decisions. |
| Model, tools, and skill parsing | Reuse the existing provider and tool boundaries. Add only the read-only parser seam needed for the native pilot. The Python host still runs providers and guarded tools. |
| Permissions and external content | The host owns schema checks, permissions, approvals, sandboxing, credentials, and framing of untrusted content. A decision from Rust is a request, not permission to act. No extension hook can override a denial. |
| Persistence and background work | Keep SQLite, `.og` files, session and run stores, receipts as specified by ADR-0011, and the job queue with their existing owners. No dual writers, new schema, or replacement event log. |
| Product surfaces | Keep the CLI, Textual, FastAPI, channels, SDK, and web frontend on their existing contracts. Use typed runtime events as observations, not as a way to intercept policy decisions or issue side effects. |

Compose implementations at boot through existing wiring and pass dependencies explicitly.
Validate required dependencies before accepting work.
Keep process services with their process owner, session resources under session shutdown, and scratch state in the turn.
Pin the implementation, not approval decisions: each effect still goes through the host's current checks.
Retain the scheduler handoff behavior covered by `TestScheduleRunnerHandoff` in `tests/test_agent_session_shutdown.py`: the departing runner stops before its sibling starts.
Do not add hot reload, installed third-party code, a Rust dynamic library plugin ABI, or executable `.og` files.
An in-process adapter is not a sandbox.

## Proposed boundary

```text
CLI, TUI, gateway, channels
            |
Python host: session lifecycle, events, guarded effects
            |
            | typed observation -> decision
            v
Turn kernel: Python reference or Rust implementation
```

The kernel is synchronous, in line with [ADR-0007](../architecture/adr/0007-keep-the-engine-synchronous.md).
The Python host observes a model or tool outcome, calls the kernel, executes the chosen action through existing adapters, and reports the observed result back.
Start with the decision made after a model response: finish, return a truncated answer, or continue to the existing guarded tool path.
Pass only the normalized fields needed for that decision, such as response text, stop reason, and whether tool calls are present.
Keep budget check timing, tool arguments, prompt assembly, streaming chunks, and event publication on the host in the first slice.
Move another decision only when its inputs, outcomes, and ordering can be tested without calling an external service.

Prefer an in-process binding for the parser pilot and then the narrow decision boundary, subject to a packaging spike and approval under [ADR-0006](../architecture/adr/0006-lock-the-tech-stack.md).
PyO3 is a candidate, not an approved dependency.
Keep the Rust code independent of the binding and keep the Python path installable without a Rust toolchain.
Use a subprocess only if isolation, independent deployment, or a non-Python host becomes a requirement that justifies transport and lifecycle costs.

## Pull request sequence

Use one feature branch and one pull request per logical change.
Keep commits atomic and use Conventional Commits.
Include the tests that prove a behavior change in the same commit as the change.
Start each branch from current upstream `main` after its dependencies merge.
Each pull request links its own issue and leaves the default installation working on its own.
Merge with a merge commit to preserve history.
Do not stack open pull requests or bundle a port with cleanup, prompt changes, new tool behavior, or a data migration.

| ID and branch | Requires | Change | Merge when |
|---|---|---|---|
| 00 `feat/rust-core-migration-plan` | None | Document the sequence and ownership rules. | Maintainers agree on the first slice and what it will measure. |
| 01 `feat/runtime-replay-traces` | 00 | Extend the existing scripted replay in `hachi.core.eval.replay` with synthetic reference traces and a comparator. No production behavior or dependency changes. | Repeated Python runs match; changing a tool request, an ordered event, or a terminal outcome makes comparison fail. |
| 02 `feat/runtime-local-baseline` | 01 | Record cold startup and warm scripted turn timings, peak memory, and the shipped `.og` corpus parse rate. | Report the revision, platform, corpus, repetitions, and median and tail timings. Separate local time from provider or tool wait. Confirm the result is useful for the project goal. |
| 03 `feat/native-runtime-toolchain` | 02 | Propose the Rust toolchain, binding, packaging, and platform support in an ADR. | Maintainers approve the stack and any dependencies under ADR-0006 before code that requires them lands. |
| 04 `feat/objectgraph-rust-parser` | 03 | Implement read-only parsing of `.og` content in Rust and compare it with the Python parser in tests. No runtime call sites or release changes. | Match structured output and failure behavior for the conformance fixtures, shipped skills, Unicode, line endings, malformed input, and the node limit. |
| 05 `feat/objectgraph-native-wheel` | 04 | Prove native artifact builds and clean installation with an explicitly selected parser pilot. Keep file I/O and parser errors at the Python boundary; do not switch policy inputs or enable the native parser by default. | Verify plain installs without Rust and native install and import on declared targets. Measure the parser through the binding, including conversion costs. |
| 06 `feat/turn-response-decision` | 01 | Extract the Python decision after model generation without changing `ExecutionLoop.run` or its side effects. | Reference traces match for empty, final, and truncated replies, and for responses with tool calls. |
| 07 `feat/turn-response-rust` | 05, 06 | Port only that decision to the native module and run the same reference traces against it offline. | Both implementations produce the same decisions without duplicate model calls or tool execution. Keep Python as the runtime default. |
| 08 `feat/turn-runtime-opt-in` | 07 | Select the experimental backend at session admission, expose the selection in diagnostics, and verify the supported way to turn it off. | Compatibility checks pass with the native module absent and enabled. Reopening compatible existing state in a Python-backed session works without replaying an in-flight turn. |

Pull request 06 can be implemented independently once 01 merges.
Treat the parser as a test of parity and packaging, not evidence that turns need a port.
Check native artifacts on the proposed Linux, macOS, and Windows targets before declaring support, and keep Python available wherever native support is absent.
Leave `.og` ranking, authoring, usage writes, and security-policy parsing in Python.

## First implementation pull request

Extend the replay that already runs the real `ExecutionLoop` with a scripted model.
Start with final text, an empty response, truncated output, and a tool round trip using a deterministic recorder tool.
Capture normalized model requests, tool call and result pairing, ordered lifecycle events, and the returned outcome.
Retain call IDs and their relationships while normalizing generated IDs and clocks.
Test the comparator itself with a changed tool request, a changed event order, and a changed outcome.
The fixture traces are test data, not a new session log.
Do not capture real user sessions, provider secrets, or live untrusted content.

Before opening the pull request, run its focused tests, the existing eval, and the full preflight gate on the pinned base and branch if a failure needs attribution.
Report actual counts, the tested revision, and any failure shared with the base.
Do not weaken a failing test to get a green branch.
Do not add Cargo, PyO3, configuration flags, or new production interfaces in this pull request.

## Expansion gates

After the first decision ships as an opt-in, move at most one behavior per pull request.
Cover budget and iteration boundaries, cancellation before and during a stream, tool-result pairing and order, and suspend and resume before moving each behavior.
Use existing denied and timed-out approval cases and malformed-tool cases to prove that the native decision never changes what the host permits.
Require identical results, not identical thread timing.
Verify direct sessions, gateway sessions, and subagents as the relevant paths change.
Keep durable session and run formats, receipts, REST and SSE payloads, and their existing owners unchanged.

Pin the backend for the life of the session.
If a native backend fails during a turn, use the existing error and recovery paths, never start the turn over in Python.
An action with an unknown outcome must not be retried as part of switching backends.
Require restart, rewind, schedule handoff, and resume checks before proposing any change to the default.

## When to stop

Approve the trace harness first, not the whole port.
Before approving native work, agree on the primary goal and its success measure.
For portability, require a turn slice you can build and replay from Rust without the Python interpreter.
For performance, choose a named local workload and agree on its minimum improvement and acceptable regressions before the pilot.
Count binding and data conversion costs in the result.
If compatibility or the chosen benefit does not justify the cost of keeping two implementations, keep the Python boundaries and stop the port there.
