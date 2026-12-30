# ADR-0013: Build the desktop app with Tauri, around the web UI

- Status: Accepted
- Date: 2026-12-29
- Deciders: Hachi maintainers
- Related: [ADR-0006](0006-lock-the-tech-stack.md), [ADR-0008](0008-version-the-gateway-api.md), [the desktop app's architecture](../desktop-app.md), and the 2026-12-29 entry in [`DECISIONS.md`](../../DECISIONS.md)

## Context

`hachi serve` shows Hachi in a browser tab.
You need a terminal to start it, and a tab is easy to lose.
The maintainer asked for a desktop app with every feature of the web UI, and for low memory use.

The web UI and the gateway stay the product: the app must not become a second front end.
So the choice is what draws the window: a browser engine that ships with the app (Electron), or the one that the operating system has (Tauri).

Two minimal shells were built on 2026-12-29, Electron 45.8.2 and Tauri 2.13.1, and loaded the same web UI from the same gateway with a fake model.
The numbers are the physical memory of all of a shell's processes on an Apple M5 Pro with macOS 27.4, without the gateway, which adds about 95 MB to both.
A covered window gives its graphics memory back, so only samples with a visible window count.

| Stage | Electron | Tauri |
|:--|:--|:--|
| Idle | 153 and 227 MB | 104, 111, and 237 MB |
| Every page visited | 295 and 316 MB | 166, 222, and 291 MB |
| 30 streamed turns | no sample with a visible window | 203 and 206 MB |
| Size of the app on disk | 252 MB | 4 MB |

The Mac was in use during the runs, and two or three samples per cell can't settle the exact difference.
In every row that has both, Tauri's lowest sample and its median were below Electron's.

The same shells were tested for what the web UI needs:

| Need | Electron | Tauri on macOS |
|:--|:--|:--|
| Sign-in popup that the page can watch | works | works, with a window that the app builds |
| Notifications | not tested | WebKit refuses them, so the app hands them to macOS |
| Microphone | not tested | the request reaches the question that macOS asks |
| Frames while a reply streams | not measured | about 60 per second, where Chrome drew about 120 on the same display |

## Decision

We will build the desktop app with Tauri 2 in `desktop/`, written in Rust.

1. The app shows the web UI that the gateway serves at `http://127.0.0.1:8787`.
   It holds no copy of the UI and no feature of its own.
2. The app starts the gateway, or uses one that already runs, and stops only a gateway that it started.
3. The gateway keeps its rules for tokens and addresses.
   The app reads the token from where the gateway keeps it, and gives it to the page the way `hachi serve --open` does.
4. A page can reach three commands of the app, all for notifications, and only from the gateway's address.
5. macOS comes first.
   The code compiles for the other systems where that costs little, but nothing is promised there until someone tests it.

This adds a job to the list in ADR-0006:

| Job | Tool |
|:--|:--|
| Desktop shell | Tauri 2 in Rust 2024, with `cargo`, `rustfmt`, and `clippy` |
| HTTP client in the shell | `ureq`, without TLS, because it only talks to the gateway |
| Calls to macOS | the `objc2` crates |

## Alternatives considered

1. Electron.
   It draws the UI with the same engine as Chrome on every system, and has the more mature tools for tests.
   Rejected because it used more memory, by median, in both stages that could be compared, and adds about 250 MB to the app.
2. A web app that the browser installs.
   Rejected because it can't start the gateway, so you would still need a terminal.
3. A native UI.
   Rejected because every feature would have to be built and kept up twice.

## Consequences

Positive: the app is small, a feature of the web UI is in the app without more work, and a security fix for the engine arrives with the operating system.

Negative / cost: Rust is a third language in the repository.
WebKit isn't Chrome, so the web UI now has to work in both, and each system has another engine.
WebKit caps the page at about 60 frames per second, and only a private setting lifts that.
Tauri lacks parts that this app needs on macOS, so `desktop/src/webview` calls the system itself, with `unsafe` code that needs a careful review.

Reversibility: medium.
The gateway and the web UI know nothing about the app, so another shell could replace `desktop/` without changing them.
