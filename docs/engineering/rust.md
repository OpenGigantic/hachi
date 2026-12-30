# Rust and the desktop app

This page says how the desktop app in `desktop/` is organized and written.
The app is built with Tauri 2 in the 2024 edition of Rust ([ADR-0013](../architecture/adr/0013-build-the-desktop-app-with-tauri.md)).
How its parts work together is on [the architecture page](../architecture/desktop-app.md).

## Keep it thin

The app shows the web UI and looks after the gateway.
It has no features of its own.

- A feature goes into the web UI or the gateway, so that `hachi serve` has it too.
- Code belongs in the app only when a web page can't do it: a window, a menu, a process, or a question to the operating system.
- The web UI doesn't know that it runs in the app.
  Don't add checks for the app to `frontend/`.

## Layout

```
desktop/
  src/
    app.rs        puts the parts together
    gateway/      finds, starts, watches, and stops the gateway
    window/       the window, the menu, and what a page may open
    webview/      calls to the operating system that Tauri has no function for
    scripts/      JavaScript that runs before the page
  pages/          the pages that the app shows itself
  tests/          tests with real processes
```

- `gateway` knows nothing about windows, so all of it can be tested without one.
- Code for one operating system goes into `webview`, behind `#[cfg(target_os = "...")]`.
- The rules on size and names from [the structure page](structure.md) apply here too.

## Style

- `rustfmt` formats the code, and `clippy` runs with its pedantic rules.
  Both have to pass without a warning.
- Return a `Result` instead of calling `unwrap` or `expect`.
  Tests may use both.
- Errors that you can see are variants of `StartError`, made with `thiserror`.
  Their text says what happened and what you can do.
- Don't ignore an error silently.
  Log it with `log`, or say in a comment why it doesn't matter.
- Every public item has a doc comment.
- Add a crate only when the standard library, Tauri, or a crate that is already there can't do the job.
  Each one adds to the size of the app and to what a security review has to cover.

## Threads

Tauri runs the window on the main thread.
Never block it: work that waits for a process, a file, or the network runs on a thread of its own.
The one exception is quitting, which waits until the gateway has saved your sessions.

Don't hold a lock while you call into Tauri or wait for something.

## Unsafe code

`unsafe` is an error everywhere except in `desktop/src/webview`, where macOS has to be called directly.
Each block has a `SAFETY` comment that names the rule it relies on, such as which thread it runs on or how long a pointer lives.
Before you add one, check whether a newer version of Tauri has a function for it.

## What a page may do

A page in the window holds the token of the gateway, so these rules have no exceptions:

- Only the address of the gateway loads in the main window.
- A command that a page can call is named in `build.rs`, and allowed for one window and one address in `desktop/src/webview`.
  Adding one changes the security of the app, so ask first.
- Text that comes from a page or a process is never put into a script or HTML without encoding it.

## Tests

- Unit tests sit in the module they test.
- `desktop/tests` starts real processes, with a fake gateway in Python.
- Never use port 8787 or your own home folder in a test.
  `HACHI_DESKTOP_PORT` changes the port, and `HOME` with `CFFIXED_USER_HOME` the home folder on macOS.
- Give each test a port below 32768.
  The operating system hands out the higher ones to connections, and tests that shared them failed now and then.
- Wait for a condition, not for a time.
- Tests that open the window need the feature `window-tests`, so that `cargo test` never opens one on your screen.
  [The app's README](../../desktop/README.md) says how to run them.

```bash
cd desktop
cargo fmt --check
cargo clippy --all-targets --all-features -- -D warnings
cargo test
```
