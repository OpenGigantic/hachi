# Native extension module

`native/` holds the optional Rust extension for Hachi's model response decision and read-only ObjectGraph parser pilot.
The host package, `hachi-og`, stays pure Python and works on its own.
The `hachi-og-native` wheel contains the compiled `hachi_native` module (`choose_model_response_action` and `parse_og_str`).
The host package stays on Python and does not load the native module by default.
File reads, parser error handling, ranking, authoring, writes, and security-policy parsing stay in Python.

## Supported targets

The native wheel builds for these targets:

- Linux x86-64, with a `manylinux_2_34` tag.
- macOS arm64, on macOS 11 and later.
- Windows x86-64.

CI builds and checks the wheel on Ubuntu, macOS, and Windows.

## Rust checks

Run these commands from the `native/` directory:

```bash
cd native
cargo fmt --check
cargo test --locked --workspace
cargo clippy --locked --workspace --all-targets -- -D warnings
```

## Build the wheel

From the `native/` directory, build the release wheel into `dist-native/`:

```bash
cd native
uvx --from maturin==1.12.6 maturin build --release --locked --compatibility manylinux_2_34 --interpreter python --out ../dist-native
```

## Verify the wheel

Build the host wheel and sdist first with `uv build` at the repository root.
Then run the host-only check and the native check from the repository root:

```bash
uv run --no-project --python 3.11 --with dist/*.whl python scripts/verify_native.py --product
uv run --no-project --python 3.11 --with dist/*.whl --with dist-native/*.whl python scripts/verify_native.py --native --product
```

CI runs both checks on Python 3.11, 3.12, 3.13, and 3.14.

## License

The native crate and wheel use the Apache License 2.0.
See [LICENSE](../LICENSE) and [NOTICE](../NOTICE).
