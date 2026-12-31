# Test suite guide

Use this guide to run Hachi's tests from one focused test through the full local gate.
The commands assume you run them from the repository root.

## 1. Prepare the repository

Install the development dependencies before running Python checks:

```bash
uv sync --extra dev
```

Install frontend dependencies when you plan to run the frontend checks or full preflight:

```bash
npm ci --prefix frontend
```

Tests use temporary homes and temporary databases from `tests/conftest.py`.
They do not require a model provider key.

## 2. Find the tests for your change

Read [the testing standards](../engineering/testing.md) to choose unit, integration, or end-to-end coverage.
New tests go under the matching directory as those areas are cleaned up.
Most existing tests remain directly under `tests/`.

For the current process-level end-to-end test, use `tests/e2e/`.
For tests that wire real Hachi components together, use `tests/integration/`.
For a focused regression, run the test module that covers the behavior you changed.

## 3. Run a focused Python test

Run one test module while you are iterating:

```bash
uv run pytest -q tests/test_checkpoints.py
```

Run only the process-level end-to-end tests with:

```bash
uv run pytest -q tests/e2e
```

Run the integration tests with:

```bash
uv run pytest -q tests/integration
```

Replace the example path with the test module for your change.
Pytest uses `--dist=loadfile` and `--import-mode=importlib` from `pyproject.toml`.
CI and `scripts/preflight.py` run the full suite with `-n auto --maxprocesses=6`, so tests from one file stay on the same worker.
Plain `uv run pytest -q` stays sequential and skips the xdist startup cost for single-file runs; pass the same flags when you want parallel workers.

## 4. Run the full Python suite with coverage

Run every Python test and enforce the configured coverage floor:

```bash
uv run pytest -q -n auto --maxprocesses=6 --cov --cov-report=term:skip-covered
```

The coverage floor is set in `pyproject.toml`.
CI runs this command in the `test` job, and `scripts/preflight.py` runs the same flags without the report option.
The suite can take several minutes, so let it finish and record the actual pass, fail, skip, and coverage counts.

## 5. Run frontend checks

Run the frontend contract, type, test, and format checks used in CI:

```bash
npm run --prefix frontend check:api
npm run --prefix frontend typecheck
npm run --prefix frontend test
npm run --prefix frontend check:format
```

Build the frontend when your change affects the build or when you run full preflight:

```bash
npm run --prefix frontend build
```

## 6. Compare the web UI in two browser engines

`tests/e2e/web_ui` runs the built web UI on a real gateway with a fake model, in WebKit and in Chromium.
WebKit is the engine that the desktop app has on macOS.
The tests need the `browser` extra and both engines, and skip without them:

```bash
npm run --prefix frontend build
uv run --extra dev --extra browser playwright install webkit chromium
uv run --extra dev --extra browser pytest -q tests/e2e/web_ui
```

No window opens.
They don't run on Windows.
CI runs them on Linux when a pull request changes the web UI or the Python code.

The desktop app has its own tests, which `cargo test` in `desktop` runs.
[Its README](../../desktop/README.md) also says how to run the ones that open windows.

## 7. Run the local gate

Run the full preflight before you report a change as complete:

```bash
uv run python scripts/preflight.py
```

The full gate runs the Python suite with coverage and the frontend checks when `frontend/node_modules` exists.
Use quick mode during development when you need the faster static checks:

```bash
uv run python scripts/preflight.py --quick
```

Quick mode skips the full Python test suite and frontend build.
It does not replace the full gate before merge.

## 8. Read the CI results

On pull requests, CI runs the full Python suite, the tests that need an optional extra, SQLite backend tests on Ubuntu and Windows, clean-home first-run checks on Ubuntu, macOS, and Windows, lint and architecture checks, security checks, skill lint, evaluation cases, and frontend contract checks.
The macOS workflow runs the SQLite backend tests on macOS, and shows the warning "Not tested on macOS" when GitHub had no machine for them.
The pull request workflow separately checks the title, description, issue link, and commit messages.

A pull request that changes the web UI also gets pictures of every page before and after the change, in dark, in light, and at phone size.
The summary of the "Web UI pictures" run names the pages that differ, and its artifacts hold the pictures for 14 days.
A difference passes, so look at the pictures.
The run fails when a page has a script error, is wider than the screen, or calls another server.
To compare two builds on your computer, see the top of `scripts/compare_screens.py`.

Open the failed job in the pull request's Checks tab.
Read the first failing command and its test output before changing code.
Rerun the focused test after a fix, then run the full local gate.

## 9. Report the run

In the pull request description, list the commands you ran and their real results.
Include pass, fail, and skip counts for pytest and the coverage percentage when you ran coverage.
Name any check you could not run and say why.

## What a process-level end-to-end test does

`tests/e2e/test_gateway_session_stress.py` starts a real gateway process with an isolated home directory.
The test waits for the server to report its temporary port, then uses authenticated HTTP requests to exercise health checks, authorization, session limits, session closure during an active chat, concurrent messages, and shutdown.
The model is a deterministic fake inside the server process, so the test covers process and HTTP boundaries without a model API key.
