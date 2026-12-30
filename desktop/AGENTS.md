# Rules for the desktop app

These rules add to the root `AGENTS.md` and to `docs/engineering/rust.md`, which has the full standard.
They cover the Tauri app in `desktop`.

## Commands

```bash
cargo fmt                                                  # format
cargo clippy --all-targets -- -D warnings                  # lint; must be clean
cargo test                                                 # unit tests and tests with real processes, no windows
npx -y @tauri-apps/cli@2.13.1 build --debug --bundles app  # a development app
```

A development app runs the Hachi of this checkout, from `.venv`, and shows `frontend/dist`.
Build the web UI first with `npm run build --prefix frontend`.

## Rules

- The app has no features of its own.
  A feature goes into the web UI or the gateway.
- The web UI doesn't know about the app, so don't add checks for it to `frontend`.
- Only the address of the gateway loads in the main window, because its page holds the token.
- A page may call the three notification commands and nothing else.
  Adding a command changes the security architecture, so ask first.
- Don't give the app its own token, and don't change the port.
  Past conversations belong to the token, and the web UI's saved state and account sign-ins belong to the address.
- The app stops only a gateway that it started.
- Keep `unsafe` in `src/webview`, with a `SAFETY` comment on each block.
- Tests never use port 8787, your home folder, or your keychain.
- Never let a test open the browser or a macOS permission prompt.
- Ask before you run anything that opens the app's window, such as the tests with `--features window-tests` or `benchmarks/desktop`, and never in a loop.
  The windows appear on the screen of the person who works there.
