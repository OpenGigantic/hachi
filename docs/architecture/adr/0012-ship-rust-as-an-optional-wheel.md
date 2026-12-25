# ADR-0012: Build an optional native wheel

- Status: Proposed
- Date: 2026-12-25
- Deciders: Hachi maintainers (approval pending)
- Related: [ADR-0006](0006-lock-the-tech-stack.md), [ADR-0007](0007-keep-the-engine-synchronous.md), and the [Rust migration plan](../../plans/rust-core-migration.md)

## Context

Hachi builds `hachi-og` with Hatchling, including the web UI in release artifacts through `hatch_build.py`.
The Python runtime on the migration branch has a replay baseline and a pure decision function named `choose_model_response_action`.
A standalone Rust prototype matched Python on 66 synthetic inputs without a binding or any external effects.
That result verifies the decision in isolation, not installation, conversion costs, or a full turn using the native module.
The proposed goal is portability: build and replay a bounded decision in Rust without Python, while leaving Hachi's default install and runtime unchanged.

## Decision

Keep Hatchling as the build backend for `hachi-og` and leave its default dependency list, wheel, source distribution, and release job independent of the Rust build.
Propose a separate wheel for the native module, built with [maturin](https://www.maturin.rs/distribution.html) and bound with [PyO3](https://pyo3.rs/main/building-and-distribution.html).
Give the module a separate import name so neither wheel owns the other's files.
Keep the Rust library independent of PyO3 and use a thin synchronous binding that translates inputs, results, and errors without running side effects.
The native module does not own file access, model calls, tools, approvals, or persistence.

Build the first wheels for CI and local use only, with no upload to PyPI, default extra, or native source distribution.
Pin the Rust compiler, PyO3, and maturin, and commit the Cargo lockfile in the implementation pull request once maintainers approve those tools and versions.
Build and install matching host and native artifacts from the same commit for the pilot.
Python stays the default even when the native wheel is installed.
If you explicitly request an unavailable or incompatible backend, reject that selection before work begins and tell you how to use Python.
If a native failure interrupts a turn, report it through the existing error path without replaying the turn.

### Verification before declaring support

- Verify the existing `hachi-og` wheel and source build on Linux, macOS, and Windows with no Rust toolchain or native package available.
  Run the installed CLI from outside the checkout so it cannot import the source tree by accident.
- Start with Linux x86-64 on a declared manylinux baseline, macOS arm64, and Windows x86-64.
  Try PyO3's `abi3-py311` for standard CPython 3.11 through 3.14 to reduce the number of wheels, and test import and parity on every claimed OS, architecture, and interpreter combination.
  Do not claim support for free-threaded or untested targets.
- Bind the existing pure decision in the packaging experiment and compare results with Python on the same recorded observations.
  Verify default startup with the native module absent and installed, and check that an explicitly requested incompatible module fails before the host acts.
- Use the read-only ObjectGraph parser as the first larger pilot.
  Compare structured results and failures against Python using the conformance fixtures, shipped `.og` files, and parser edge cases.
  Keep file reads, ranking, authoring, writes, and security-policy parsing in Python.
  Include conversion costs in measurements and do not infer a turn speedup from parser throughput.

## Alternatives considered

1. Replace Hatchling with maturin in the main package.
   That makes the existing source build and release path depend on Rust and puts the current web UI packaging at risk before the native code is useful to users.
2. Call a Rust subprocess in production.
   That adds process startup, transport, and failure handling to a synchronous decision that does not need a separate process.
   A subprocess can still run the offline parity driver.
3. Keep Python only.
   Keep this option if the proposed portability goal is not useful or two implementations cost more to maintain than the native path is worth.

## Consequences

Existing users install and run the Python package as before.
Native builds add a separate artifact matrix, compatibility checks, and dependency review.
Dropping the pilot does not require migrating stored data or rebuilding the Python package with a different backend.
This proposal adds no dependencies and does not approve publishing native artifacts.
