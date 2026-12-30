# Architecture

Hachi is a local-first autonomous agent engine.
This document describes the major components and how they interact.

## Overview

```
User input
    │
    ▼
┌─────────────────────────────────────────────────┐
│  Entry points (CLI / TUI / Gateway / Channels)  │
│  src/hachi/cli/main.py                          │
│  src/hachi/tui/cockpit/app.py                   │
│  src/hachi/gateway/fastapi_app.py               │
└──────────────────────┬──────────────────────────┘
                       │ session.chat()
                       ▼
          ┌────────────────────────┐
          │  Orchestrator          │  src/hachi/gateway/orchestrator.py
          │  (session boot, wiring)│
          └────────────┬───────────┘
                       │ run()
                       ▼
          ┌────────────────────────┐
          │  ExecutionLoop (ReAct) │  src/hachi/core/agent/_loop.py
          │  tool calls ↔ LLM     │
          └────────────┬───────────┘
              ┌────────┴────────┐
              ▼                 ▼
    ┌──────────────┐   ┌─────────────────┐
    │ ToolRegistry │   │ BaseLLMClient   │  src/hachi/core/llm/_client.py
    │ (tools./)    │   │ (Anthropic API) │
    └──────────────┘   └─────────────────┘
```

## Key entry points

| Path | Role |
|------|------|
| `src/hachi/cli/main.py` | Builds the Typer app and registers the command groups |
| `src/hachi/cli/commands/` | One module per command group, each with a `register(app)` or a Typer sub-app |
| `src/hachi/cli/launch.py` | Starts a session in the terminal: the Textual TUI, the Rich REPL, or one task |
| `src/hachi/cli/gateway_server.py` | Runs the gateway HTTP server for `hachi gateway`, `hachi serve`, and the TUI |
| `src/hachi/cli/gateway_runtime/` | In-process gateway runtime: one mixin per API area |
| `src/hachi/gateway/orchestrator.py` | Session boot: wires workspace, tools, LLM, memory |
| `src/hachi/core/agent/_loop.py` | ReAct execution loop; drives tool calling |
| `src/hachi/core/agent/_turn_context.py` | Frozen per-turn snapshot (no shared mutable state) |
| `src/hachi/og_engine/` | ObjectGraph (`.og`) parser and skill indexer |
| `src/hachi/tools/` | All LLM-callable tool implementations |
| `src/hachi/tui/cockpit/app.py` | Textual UI ("Hachi Cockpit") |
| `src/hachi/gateway/fastapi_app.py` | FastAPI control plane (REST + SSE) |
| `src/hachi/core/events/_taxonomy.py` | Typed event contract consumed by TUI and gateway |
| `desktop/src/app.rs` | The [desktop app](desktop-app.md): a window around the web UI, with the gateway behind it |

## Core loop (`src/hachi/core/agent/_loop.py`)

The loop implements the ReAct (reason + act) pattern:

1. Build a `TurnContext`, a frozen snapshot of the current turn state.
2. Call the LLM with the full message history + tool specs.
3. For each tool call in the response: validate via `PermissionGate`, dispatch to the matching `ToolSpec`, and append the result.
   Calls of one response run at the same time, except those that use the files, which run in their order (`_safety_guards.py`).
4. If the response is a final text message, emit `session.chat.completed` and return.
5. If the iteration limit is reached, return a partial summary with `status=incomplete`.

There is no shared mutable state per turn.
`TurnContext` is a frozen dataclass; all accumulation happens in local lists that are flushed to the shared history only on a clean turn exit.

## ObjectGraph (.og) skill system (`src/hachi/og_engine/`)

Skills are `.og` files, not markdown.
Each file is a graph of typed nodes.
The agent reads skills in three ranked passes, stopping as soon as it has what it needs:

| Pass | Content | Cost |
|------|---------|------|
| Pass 1: index | `::index` routing table (~30 tok / file) | Very cheap |
| Pass 2: dense | `::dense` summaries for matching candidates | Cheap |
| Pass 3: full | `::full` content for the single best node | Exact skill size |

Key components:

- `SkillEngine` (`engine.py`): indexes `.og` files; provides `search()` (BM25), `peek()` (Pass 2), `resolve_node()` (Pass 3), and persistent usage tracking (`state_dir/skill_usage.json` via `get_hachi_paths()`).
- `parse_og_file()` (`parser.py`): pure-Python parser; `.og` is data, never code.
- `lint_og_file()` (`engine.py`): structural linter; `missing-index` and `dense-over-budget` are errors for skill-role nodes, blocking in CI.
- Qualified node IDs: nodes are indexed as `<file-stem>:<node>` to prevent silent shadowing between user, community, and built-in skill files.

Default skill library: `src/hachi/default_skills/**/*.og`

## Memory (`src/hachi/core/`)

Three-layer split:

| Layer | Location | Purpose |
|-------|----------|---------|
| Active context | In-memory message history | Managed per-turn by `MemoryManager`; compacted asynchronously via the jobs queue |
| SessionStore | `state_dir/sessions.db` (SQLite) | Per-session transcript; every turn appended, also after a restart |
| Long-term memory | `.og` files in `data_dir/memory/`, indexed in `state_dir/memory_index.db` | Long-lived facts: the user's profile, the agent's directives, workspace facts, and past-session episodes ([memory guide](../guides/memory.md)) |

Memory writes go through the jobs queue (`src/hachi/jobs/queue/`), never inline during the turn.
`MemoryGuard` quarantines writes from untrusted content.
Failed writes surface in the `jobs/failed` read-model (visible in the TUI badge).

## Permission gating (`src/hachi/core/security/_permissions.py`)

`device-permissions.og` (in the platformdirs config dir) declares:

- Allowed filesystem roots (reads and writes)
- Allowed / blocked shell commands
- MCP server toggles
- Integration scopes

The tier is in `settings.toml` too.
`permissions_in_force` in `src/hachi/core/config/_permission_tier.py` builds the gate for a session from the strictest tier that either file or `HACHI_PERMISSION_TIER` names, and everything that shows the tier reads it there.
`save_permission_tier` in the same module writes both files, and every place where a user chooses a tier calls it.

A change of `device-permissions.og` reads the file and writes it back inside `lock_permissions`, and a change of `settings.toml` does so inside `lock_settings`, because the terminal and a gateway can make one at the same moment.
Code that needs both takes `lock_permissions` first.
Reading takes no lock, so Hachi also starts when it can't write to that folder.

`PermissionGate` wraps every OS-touching tool call and checks the gate at call time, not as a prompt.
Denials emit `tool.call.denied` runtime events.

Below the `unrestricted` tier, the command allowlist isn't enough on its own, because `git`, `npm`, `pip`, `find`, and `open` can all run other programs.
Two more checks apply to commands on the allowlist:

- `src/hachi/core/security/_command_policy.py` lists the sub-commands and options that are safe, and refuses the rest.
  To allow a new form, add it there, not to `device-permissions.og`.
- `src/hachi/tools/_terminal_workspace_guard.py` reads the repository's Git config and the project's `.npmrc` before the command runs, refuses settings that aren't known to be safe, and turns off Git hooks for the command.
  It also asks Git which folders the repository has, and next to a blocked folder it lets only the forms in `_repository_exposure.py` run.
  That is a best effort (BB-528), because Git doesn't report every working folder, and a copy of a repository can be anywhere.

The gate also refuses to write inside a `.git` folder, because hooks and settings there run the next time Git does.

In a guided gateway session, `InteractivePermissionGate` turns an ordinary denial into an approval request.
`PermissionResult.final` marks the denials that no approval can lift, and the gate refuses those without asking.
A request waits in `PendingApprovalRegistry` until `POST /approvals/{id}` answers it, it times out, or its turn ends (`src/hachi/core/security/_turn_approvals.py`).
Only a turn posted to `/sessions/{id}/messages` has a person to ask.
Every other turn, and every sub-agent, is refused at once.

## MCP servers (`src/hachi/core/mcp/`)

Each session has its own `MCPManager`, with its own connection to every server.
`_configure_mcp_servers` in `src/hachi/gateway/orchestrator.py` decides which servers may start, and `src/hachi/gateway/mcp_boot.py` starts them side by side.

`OfferedTools` (`_offered_tools.py`) registers a server's tools as `<server>_<tool>`, labels their answers as untrusted, and declares whether they send data.
A server's `notifications/tools/list_changed` only sets a flag, because the thread that reads it also has to read the new list.
`OfferedTools.follow` asks for that list after each MCP tool call and at the start of each turn, and registers what is new through the same code as at the start.
A tool that is added later can't take the name of a tool that Hachi already has.

A 404 to a request that names a session means that the server forgot the session and didn't run the request.
The client then starts a new session and sends the request once more.
Any other unanswered call is never sent again (BB-120).

## Sub-agent delegation (`src/hachi/core/agent/_sub_agent.py`)

`delegate_task(role="...", task="...")` creates a scoped `ToolRegistry`, loads the matching `brain-<role>.og` via `RoleResolver`, and runs a child `ExecutionLoop` in isolation.
The report is the tool's result, and the delegation log keeps a copy.
An empty answer counts as an error, and a long one is cut with a note that says how much is missing (`_shortened_text.py`).

`delegate_parallel_tasks` runs its tasks through `src/hachi/tools/_parallel_delegation.py`, three at a time.
It keeps an eye on the time itself, so it asks for more than the 120 seconds that a tool call normally gets, with `take_time` from `_tool_time.py`.
It gets at most what the turn has left, minus some time for the model to use the results.
A task that runs out of time is given up through its `DelegationTerms`: its sub-agent finishes the model call that is under way, so that its cost is counted, and then starts no other call and no tool.
A tool that is already running isn't interrupted.

`RoleResolver` looks up role files in order:

1. `<platformdirs data_dir>/skills/roles/<role>.og` (user-defined overrides)
2. Legacy `~/.hachi/skills/roles/<role>.og` (read shim, for migration)
3. `src/hachi/default_skills/roles/<role>.og` (built-in)

## Runtime events (`src/hachi/core/events/_taxonomy.py`)

All significant lifecycle moments emit typed events following `<domain>.<noun>.<verb>` (for example `tool.call.started`, `session.chat.completed`, `jobs.write.failed`).
The TUI and gateway consume these via `RuntimeReadModels`, so there is no direct coupling between the loop and the display layer.

## Gateway / REST API (`src/hachi/gateway/fastapi_app.py`)

`create_gateway_app` builds the app and includes one router per API area from `src/hachi/gateway/routes/`, with their models in `src/hachi/gateway/schemas/`.

FastAPI control plane exposing:

- `POST /sessions`: create a session (lazy-boots the agent).
  While the gateway stops, it answers this and every new message with a 503, `service_unavailable`, and starts nothing.
- `POST /sessions/{id}/messages`: send a message; returns JSON.
  After a restart, the owner's first message to a saved session starts its agent again.
  `outcome` says how the turn ended, and `notice` says why when there is no answer from the model.
  Show `notice` instead of `response` when it is there.
  The `session.chat.completed` event has both fields too.
  Send an `Idempotency-Key` with each message: a repeated request then gets the first one's answer instead of a second turn.
- `GET  /sessions/{id}/events`: JSON snapshot of past events (paginated via `after`/`limit`)
- `GET  /sessions/{id}/stream`: SSE event stream (the real live-update channel; auto-reconnects).
  Each event has the `turn_id` of the turn that ran when it happened, and so do saved messages and the answer to `POST /messages`.
  A turn starts with `session.chat.started`, whose `request_id` is the sender's `Idempotency-Key` and whose `user_input` is the message.
  It ends with one `session.chat.completed` or `session.chat.failed`, whose `error` is the message that the sender gets.
  All three say what the session has used by then, in `total_tokens` and `estimated_cost_usd`, so the difference is what the turn used.
  Give each event to the message of its turn, not to the message on the screen.
  A turn goes on when its readers leave, so a client can come back to it.
  The events of the running turn are kept until it ends, up to 20,000, so a client that comes back gets the answer from its start.
  A settings change starts a new agent for each session, which goes on in the same event log.
  The turn that runs ends in the old agent.
  A failed turn isn't saved: the history has it only until another turn is saved or the gateway stops.
- `GET  /health`: liveness probe
- `POST /v1/chat/completions`: chat completions for OpenAI clients.
  Each request gets a session and an agent of its own for one turn, which starts from the messages that the client sent.
  Nothing of it is saved except its cost in the daily spending.
  `openai_messages.py` reads the conversation, `openai_turn.py` runs the turn, and `openai_errors.py` writes the errors in OpenAI's format.

Start standalone: `uv run hachi gateway --host 127.0.0.1 --port 8787 --runtime`

`hachi gateway` serves only the API, and `/` returns a JSON description of the service.
With `--web-ui` it mounts the built web UI at `/`, as `hachi serve` does, and the API routes still need the token.

## Frontend contract

The chat follows one stream for the open conversation.
In `frontend/src/lib/data/domains/`, `chatConversation.ts` reads the history and then follows the stream (`chatStream.ts`), and `chatTranscript.ts` turns the events into messages without side effects.
`chat.ts` sends messages and passes the results to the store.

The `frontend/` app generates TypeScript API types into `frontend/src/lib/data/schema.d.ts` from `openapi/hachi-openapi.json` via `openapi-typescript`.
After any gateway route change, regenerate both:

```bash
uv run hachi gateway-openapi --output openapi/hachi-openapi.json
npm run --prefix frontend generate:api
```

CI enforces this via the `frontend-contract` job: `check:api` re-exports the schema and runs `git diff --exit-code` on `schema.d.ts`, then `typecheck`.
The hand-authored UI types live in `frontend/src/lib/data/types.ts`; `schema.d.ts` is the generated transport contract (`paths` / `components["schemas"]`).
See BB-4 in `docs/bug-bank.md`.

## Platform paths

All user data goes through `get_hachi_paths()` (`src/hachi/core/config/_paths.py`), which returns platformdirs-based paths:

| Directory | Contents |
|-----------|---------|
| `config_dir` | `settings.toml`, `device-permissions.og`, `brain.og` |
| `data_dir`   | `skills/` (user skill library) |
| `state_dir`  | `sessions.db`, `channels.db`, `skill_usage.json`, `schedules.json`, `schedules-runs.json`, `checkpoints/` |
| `cache_dir`  | Transient caches |

## Architecture decisions (ADRs)

Settled decisions live in [`DECISIONS.md`](../DECISIONS.md), the running log, newest at the bottom.
A major architectural choice that needs alternatives analysis and a long-lived reference is promoted to a numbered ADR under [`docs/architecture/adr/`](adr/) (`0001…`) and linked from its `DECISIONS.md` entry.
The two-tier convention, the copy-me template, and the index are in the [ADR README](adr/README.md); `scripts/check_adrs.py` (advisory in the gate) keeps every ADR well-formed and indexed.

## CI pipeline (`.github/workflows/`)

These jobs run in `ci.yml` on every pull request and every push to `main`:

| Job | What it checks |
|-----|---------------|
| `test` | `pytest -q -n auto --maxprocesses=6 --cov`: the full suite on Linux, with the coverage floor from `pyproject.toml` |
| `optional-extras` | The tests that skip without an optional extra, with every extra and a browser installed |
| `sqlite-vec` | The sqlite memory backend's tests on Linux and Windows |
| `security` | `hachi security-audit --fail-on-high --fail-on-medium`; pip-audit on every package in `uv.lock`, for all extras and platforms (blocking on PRs, a warning on `main`); bandit (high severity blocks) |
| `lint` | `ruff check src tests` (blocking); full-tree `mypy` (advisory); `mypy-strict-gate.ini` (blocking); architecture checks: `import-linter` layering (blocking) + `deptry`/`vulture`/complexity totals (advisory); on PRs, the docstring check and the Python part of `scripts/check_standard.py` (blocking); the writing check (blocking) |
| `skill-lint` | `python scripts/lint_skills.py`: 0 errors across shipped `.og` files |
| `eval` | `hachi eval run`: replays the eval corpus through the real loop; blocks loop regressions |
| `frontend-contract` | `npm audit` on the packages the web UI ships (blocking on PRs, a warning on `main`); re-export OpenAPI, `check:api` diff on `schema.d.ts`, frontend `typecheck`, Vitest, Biome formatting; on PRs, the frontend part of `scripts/check_standard.py` |
| `installed-package` | Install the wheel with the newest dependencies it allows and hold a conversation (not in the gate) |
| `docker-smoke` | `docker compose config` + build the backend & frontend images |
| `quality-gate` | Stable aggregate check that fails unless every CI quality job succeeds |

Three more workflows report separately, so what they depend on can't change the result of `ci.yml`:

- `macos.yml` runs the sqlite memory backend's tests on macOS.
  GitHub cancels the job when it has no macOS machine free.
  Its `macOS result` check then passes with the warning "Not tested on macOS", and it fails when the tests fail or stop halfway.
- `desktop.yml` formats, lints, and tests the desktop app on macOS when a change touches `desktop/` or what the app relies on.
- `qa-dashboard.yml` publishes the test report after `ci.yml` passes on `main` ([QA dashboard](../qa-dashboard.md)).

Protect `main` with required pull requests, code-owner approval, and these status checks:
`Required quality gate`, `macOS result`, and `Title, description, issue, and commits`.
The aggregate check includes every job in the table above.
Keep the branch current with `main` before merging so the checks cover the latest base.

`scripts/preflight.py` runs these same checks locally in one command.
Get it green before proposing a push.

### Enforced layering (import-linter)

`import-linter` (config in `pyproject.toml` `[tool.importlinter]`) makes the layering below a mechanical contract, not a convention.
A new import that crosses a forbidden boundary fails the gate:

```mermaid
flowchart TB
    subgraph edges["edges · entry adapters / transports"]
        direction LR
        cli; tui; channels
    end
    subgraph service["service · the REST surface and its consumers"]
        direction LR
        gateway; client; sdk
    end
    subgraph engine["engine · the pure foundation"]
        direction LR
        core; og_engine; tools; jobs; integrations
    end
    edges --> service --> engine
    edges --> engine
    engine -. "forbidden by import-linter" .-> service
    engine -. "forbidden by import-linter" .-> edges
    service -. "forbidden by import-linter" .-> edges
    linkStyle 3,4,5 stroke:#d9534f,stroke-width:2px,stroke-dasharray:6 4
```

Solid arrows are the allowed direction of dependency.
The red dashed arrows are what `import-linter` blocks: the engine reaching back up into the service or the edges, and the service reaching up into the edges.

- `og_engine` is pure: it may depend on `core` and nothing else in the tree.
- The engine must not import the edges (`cli`, `tui`, `channels`) or the service layer (`gateway`, `client`, `sdk`).
- The service layer must not import the edges.

A handful of pre-existing inversion seams (for example `core.runtime.resume → cli.gateway_runtime`, `core.config._onboarding → gateway.workspace`) are frozen as commented `ignore_imports` entries.
They are visible debt to retire behind a `core`-owned control-plane protocol, not new couplings to copy.
Removing a seam makes its frozen entry error (so the allowlist self-cleans).
