# Hachi for the desktop

The desktop app shows Hachi's web UI in a window of its own, and runs the gateway behind it.
It is a [Tauri 2](https://v2.tauri.app) app in Rust.
The app you give to other people carries its own Python with Hachi in it, so they install nothing else.

## Work on the app

You need Rust 1.92 or later, and a checkout that `uv sync --extra dev` has set up.
In a checkout, the app runs Hachi from `.venv`, so you don't need to build a runtime.

```bash
npm ci --prefix frontend
npm run build --prefix frontend
cd desktop
cargo run
```

Before you commit, run these in `desktop`:

```bash
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test
```

The tests of the window itself are not part of `cargo test`, because they open and close the app on your screen for a few minutes.
Run them when you don't need the computer:

```bash
cargo test --features window-tests --test native                        # what the page can check
cargo test --features window-tests --test native -- --include-ignored   # also presses links and menu items
```

The second command needs the Accessibility permission for your terminal, and takes 6 minutes longer.

Set `HACHI_DESKTOP_PORT` to use another port than 8787, for example when Hachi already runs on this computer.

## Build the app for other people

The commands are the same on macOS (Apple silicon), Windows, and Linux, and build for the system they run on.
`.github/workflows/desktop-installers.yml` builds and starts the app on Windows and Linux, and lists the packages that Linux needs.
You need Rust, Node 22, and uv.
Start in the root of the repository:

```bash
uv run desktop/scripts/bundle_runtime.py build
cd desktop
npx @tauri-apps/cli@2.13.1 build --config tauri.bundle.conf.json
```

The first command builds the web UI, the wheel, and the runtime in `desktop/runtime/python`.
Pass `--wheel` with the path of a wheel to use that one instead of building it.
The second command signs the runtime, builds the app around it, and writes both results to `desktop/target/release/bundle`:

- `macos/Hachi.app`
- `dmg/Hachi_<version>_aarch64.dmg`

Tauri arranges the disk image in a Finder window, which opens for a moment.
Set `CI=true` to skip that, for example on a computer without a screen.

Run the first command again after you change Hachi, because the second one takes the runtime as it is.
Without `--config tauri.bundle.conf.json`, the app has no runtime in it and looks for `hachi` on the `PATH`.

Both commands start Hachi from the runtime, with the runtime read-only and an empty home folder.
They fail if `hachi --version` fails, or if the gateway doesn't answer `/health` and serve the web UI.

## What is in the runtime

`scripts/bundle_runtime.py` downloads the CPython that `PYTHON_VERSION` names, through `uv python install`.
It installs the wheel with the dependency versions in `uv.lock`, in builds that run on the oldest macOS that `tauri.conf.json` supports.

You can't add an extra to the app later, because it is read-only.
So the runtime has the `files` extra, with which Hachi reads PDF and Office files, although `install.sh` leaves it out.
The `memory` extra isn't in it: it would add about 112 MB, and its ONNX Runtime needs macOS 14, while the app runs on macOS 13.
Without it, memory works with keyword search.
`hachi-desktop-app.txt` in the runtime tells Hachi that it runs from the app, so that it doesn't suggest a command that adds an extra.

`UNNEEDED` in the script lists what is removed: the parts of Python for building, for Tcl/Tk, and for installing packages.
No module that Hachi can reach imports them.
To check that after you change the list, install the development dependencies into a copy of the runtime and run Hachi's test suite with it.

Every module is compiled ahead of time to a file that Python loads without looking at the source.
Python normally compares the time of the source with the one in the compiled file.
Copying the app changes those times, and Python can't write new files into a signed app, so it would compile every module at every start.

## Signing

Tauri signs the app, but not the programs and libraries among its resources.
`tauri.bundle.conf.json` therefore runs `scripts/bundle_runtime.py sign` before Tauri puts the app together.
Both use the identity in `APPLE_SIGNING_IDENTITY`, and an ad-hoc signature without it.
The identity must be in a keychain when the build starts.
`APPLE_CERTIFICATE` isn't enough, because Tauri imports that certificate after the runtime is signed.

Everything is signed for the hardened runtime, which notarization asks for.
With an ad-hoc signature, Python needs the entitlement in `RuntimeEntitlements.plist` to load its own libraries, because such a signature has no team.
With a real identity, the runtime gets no entitlement.
That case is untested, but the build fails if Python can't load its libraries.

Check a finished app with this command:

```bash
codesign --verify --deep --strict --verbose=2 target/release/bundle/macos/Hachi.app
```

macOS refuses to open an app from the internet that has an ad-hoc signature.
To give the app to other people, sign it with a Developer ID and let Tauri notarize it.
