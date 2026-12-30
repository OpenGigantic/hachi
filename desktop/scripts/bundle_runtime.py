# /// script
# requires-python = ">=3.11"
# ///
"""Build the Python runtime that the desktop app carries, with Hachi installed in it.

The runtime is a relocatable CPython in ``desktop/runtime/python``, which
``tauri.bundle.conf.json`` copies into the app. ``desktop/README.md`` has the build steps.

Usage:
    uv run desktop/scripts/bundle_runtime.py build
    uv run desktop/scripts/bundle_runtime.py build --wheel dist/hachi_og-0.4.1-py3-none-any.whl
    uv run desktop/scripts/bundle_runtime.py sign
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.verify_dist import verify_wheel  # noqa: E402

DESKTOP = ROOT / "desktop"
RUNTIME = DESKTOP / "runtime" / "python"
ENTITLEMENTS = DESKTOP / "RuntimeEntitlements.plist"
PYTHON_VERSION = "3.12.14"
_IS_WINDOWS = sys.platform == "win32"
# Where Python's own modules and its program are, which differs on Windows.
LIBRARY = "Lib" if _IS_WINDOWS else f"lib/python{PYTHON_VERSION.rpartition('.')[0]}"
PROGRAM = "python.exe" if _IS_WINDOWS else "bin/python3"
AD_HOC = "-"
# The app is read-only, so you can't add an extra later. `desktop/README.md` says why these.
EXTRAS = ("files",)
EXTRA_MODULES = ("docx", "openpyxl", "pypdf")
# Hachi looks for this file, so that it doesn't suggest a command that adds an extra (BB-1483).
MARKER = "hachi-desktop-app.txt"

# What neither Hachi nor its dependencies import. `desktop/README.md` says how that was checked.
UNNEEDED = (
    "include",
    "share",
    # Windows keeps Tcl/Tk, the import libraries, and the installed programs here.
    "tcl",
    "libs",
    "Scripts",
    "DLLs/_tkinter*",
    "DLLs/tcl*",
    "DLLs/tk*",
    "lib/pkgconfig",
    # The interpreter is linked statically, so only programs that embed Python load it.
    "lib/libpython*",
    "lib/itcl*",
    "lib/libtcl*",
    "lib/tcl*",
    # Not `thread*`, which is also Python's own `Lib/threading.py` on Windows.
    "lib/thread[0-9]*",
    "lib/tk*",
    f"{LIBRARY}/config-*",
    f"{LIBRARY}/ensurepip",
    f"{LIBRARY}/idlelib",
    f"{LIBRARY}/lib-dynload/_tkinter*",
    f"{LIBRARY}/lib2to3",
    f"{LIBRARY}/tkinter",
    f"{LIBRARY}/turtle.py",
    f"{LIBRARY}/turtledemo",
    f"{LIBRARY}/site-packages/pip",
    f"{LIBRARY}/site-packages/pip-*",
    # It names the folder that the wheel came from.
    f"{LIBRARY}/site-packages/*.dist-info/direct_url.json",
)

_MACH_O_MAGICS = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
# The flags of a .pyc file that Python loads without looking at the source (PEP 552).
_UNCHECKED_HASH = (0b01).to_bytes(4, "little")
_ASSET = re.compile(r'"(/assets/[^"]+\.js)"')
_START_SECONDS = 60
_STOP_SECONDS = 20


class BundleError(Exception):
    """The runtime can't be built, or it doesn't work."""


def run(command: Sequence[str | Path], environment: Mapping[str, str] | None = None) -> str:
    """Run a command in the repository, and return what it printed.

    Raises:
        BundleError: If the command fails.
    """
    program = shutil.which(command[0]) or command[0]  # On Windows, npm is a batch file.
    done = subprocess.run(
        [program, *command[1:]], cwd=ROOT, env=environment, capture_output=True, text=True
    )
    if done.returncode != 0:
        line = " ".join(map(str, command))
        raise BundleError(f"`{line}` failed:\n{done.stdout}{done.stderr}")
    return done.stdout


def build_wheel(folder: Path) -> Path:
    """Build the web UI, and the wheel that carries it, into a folder."""
    run(["npm", "ci", "--prefix", "frontend"])
    run(["npm", "run", "build", "--prefix", "frontend"])
    run(["uv", "build", "--wheel", "--out-dir", folder])
    return next(folder.glob("*.whl"))


def install_python(folder: Path) -> Path:
    """Download the pinned CPython into a folder, and return the root of the installation."""
    options: list[str | Path] = ["--managed-python", "--no-bin", "--install-dir", folder]
    run(["uv", "python", "install", *options, PYTHON_VERSION])
    # A link with the minor version only lies next to it.
    root = next(path for path in folder.glob(f"cpython-{PYTHON_VERSION}-*") if path.is_dir())
    # uv writes the folder of the installation into it, which names the computer of the build.
    for config in root.glob(f"{LIBRARY}/_sysconfigdata_*.py"):
        config.write_text(config.read_text().replace(str(root), "/install"))
    return root


def install_hachi(root: Path, wheel: Path, folder: Path) -> None:
    """Install the wheel and :data:`EXTRAS` with the versions of ``uv.lock``."""
    requirements = folder / "requirements.txt"
    extras = [argument for extra in EXTRAS for argument in ("--extra", extra)]
    export = ["uv", "export", "--locked", "--no-emit-project", *extras]
    run([*export, "--output-file", requirements])
    environment, wheels = _choose_wheels()
    install: list[str | Path] = [
        *("uv", "pip", "install", "--python", root / PROGRAM, "--break-system-packages"),
        *("--link-mode", "copy", "--only-binary", ":all:", "--no-deps"),
        *("--python-platform", wheels),
    ]
    run([*install, "--require-hashes", "--requirements", requirements], environment)
    run([*install, wheel], environment)


def _choose_wheels() -> tuple[dict[str, str], str]:
    """Return the environment and the platform with which uv picks wheels for the oldest system.

    Without a platform, uv picks wheels for the system of this computer.
    """
    machine = {"arm64": "aarch64", "AMD64": "x86_64"}.get(platform.machine(), platform.machine())
    environment = dict(os.environ)
    if _IS_WINDOWS:
        return environment, f"{machine}-pc-windows-msvc"
    if sys.platform == "linux":
        return environment, f"{machine}-manylinux_2_28"
    config = json.loads((DESKTOP / "tauri.conf.json").read_text())
    environment["MACOSX_DEPLOYMENT_TARGET"] = config["bundle"]["macOS"]["minimumSystemVersion"]
    return environment, f"{machine}-apple-darwin"


def remove_unneeded(root: Path) -> None:
    """Remove what the app doesn't use, and leave Python as the only program."""
    for pattern in UNNEEDED:
        for path in list(root.glob(pattern)):
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
    if _IS_WINDOWS:
        return
    programs = root / "bin"
    python = (programs / "python3").resolve()
    # The others are links, which Tauri would copy as files, and scripts that name this folder.
    for path in programs.iterdir():
        if path != python:
            path.unlink()
    python.rename(programs / "python3")


def mark_runtime(root: Path) -> None:
    """Leave the file by which Hachi recognizes that it runs from the desktop app."""
    (root / MARKER).write_text("This Python belongs to the desktop app of Hachi.\n")


def compile_sources(root: Path) -> None:
    """Compile every module so that Python never compares it with its source.

    A signed app is read-only, and copying it changes the times of its files. With the usual
    ``.pyc`` files, Python would compile the modules again at every start.

    Raises:
        BundleError: If a module doesn't compile.
    """
    for cache in list(root.rglob("__pycache__")):
        shutil.rmtree(cache)
    mode = ["--invalidation-mode", "unchecked-hash"]
    # Without -s, the files name the folder of the build. -B keeps Python from writing the usual
    # files for what compileall itself imports, which compileall would then leave as they are.
    options: list[str | Path] = ["-q", "-j", "0", *mode, "-s", root]
    run([root / PROGRAM, "-I", "-B", "-m", "compileall", *options, root / LIBRARY])
    if missing := find_uncompiled(root):
        raise BundleError(f"{len(missing)} modules aren't compiled, such as {missing[0]}")


def find_uncompiled(root: Path) -> list[Path]:
    """Return the modules that Python would compile, or compare with their source, on import."""
    tag = "cpython-" + "".join(PYTHON_VERSION.split(".")[:2])

    def is_compiled(source: Path) -> bool:
        compiled = source.parent / "__pycache__" / f"{source.stem}.{tag}.pyc"
        return compiled.is_file() and compiled.read_bytes()[4:8] == _UNCHECKED_HASH

    return [source for source in sorted(root.rglob("*.py")) if not is_compiled(source)]


def find_native_code(root: Path) -> list[Path]:
    """Return the programs and libraries in a folder, by what is in them."""

    def is_native(path: Path) -> bool:
        with path.open("rb") as file:
            return file.read(4) in _MACH_O_MAGICS

    return [path for path in sorted(root.rglob("*")) if path.is_file() and is_native(path)]


def codesign_command(path: Path, identity: str) -> list[str | Path]:
    """Return the command that signs one program or library as notarization asks.

    The hardened runtime loads only libraries of the team that signed the program. An ad-hoc
    signature has no team, so only then the program gets an entitlement that allows others.
    """
    command: list[str | Path] = ["codesign", "--force", "--sign", identity, "--options", "runtime"]
    command += ["--prefix", "ai.hachi.desktop."]
    if identity != AD_HOC:
        command.append("--timestamp")
    elif path.name == "python3":
        command += ["--entitlements", ENTITLEMENTS]
    return [*command, path]


def sign_runtime(root: Path, identity: str) -> None:
    """Sign every program and library, because Tauri signs none of the app's resources."""
    native = find_native_code(root)
    for path in native:
        run(codesign_command(path, identity))
    print(f"Signed {len(native)} files with the identity {identity!r}")


@contextmanager
def read_only(root: Path) -> Iterator[None]:
    """Take away the permission to write into a folder for a while."""
    paths = [root, *root.rglob("*")]
    modes = {path: path.stat().st_mode for path in paths}
    try:
        for path, mode in modes.items():
            path.chmod(mode & ~0o222)
        yield
    finally:
        for path, mode in modes.items():
            path.chmod(mode)


def _isolate(home: str) -> dict[str, str]:
    """Return the environment of a Hachi that finds nothing of yours."""
    environment = {"HOME": home, "HACHI_SECRET_STORE": "dotenv"}
    if _IS_WINDOWS:
        folders = ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP")
        kept = {name: os.environ[name] for name in ("SYSTEMROOT", "PATH")}
        return {**environment, **kept, **dict.fromkeys(folders, home)}
    return {**environment, "CFFIXED_USER_HOME": home, "PATH": "/usr/bin:/bin"}


def verify_runtime(root: Path) -> None:
    """Start Hachi as the app does, from a read-only runtime and with an empty home folder.

    Raises:
        BundleError: If Hachi doesn't start, or doesn't serve its web UI.
    """
    python = [str(root / PROGRAM), "-I", "-X", "utf8"]
    hachi = [*python, "-m", "hachi"]
    with read_only(root), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        environment = _isolate(home)
        print(run([*hachi, "--version"], environment).strip())
        run([*python, "-c", f"import {', '.join(EXTRA_MODULES)}"], environment)
        _verify_gateway(hachi, environment, Path(home))


def _verify_gateway(hachi: list[str], environment: Mapping[str, str], home: Path) -> None:
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    address = f"http://127.0.0.1:{port}"
    output = home / "gateway.log"
    command = [*hachi, "serve", "--port", str(port), "--no-require-key"]
    with output.open("wb") as log:
        gateway = subprocess.Popen(
            command, cwd=home, env=environment, stdout=log, stderr=subprocess.STDOUT
        )
    try:
        _wait_until_healthy(gateway, address)
        script = _ASSET.search(_fetch(f"{address}/"))
        if script is None:
            raise BundleError("The gateway doesn't serve the web UI")
        _fetch(address + script[1])
    except (BundleError, OSError) as error:
        raise BundleError(f"{error}\n{output.read_text(errors='replace')}") from error
    finally:
        gateway.terminate()
        try:
            gateway.wait(_STOP_SECONDS)
        except subprocess.TimeoutExpired:
            gateway.kill()
            gateway.wait()
    print("The gateway answers and serves the web UI")


def _wait_until_healthy(gateway: subprocess.Popen[bytes], address: str) -> None:
    deadline = time.monotonic() + _START_SECONDS
    while gateway.poll() is None and time.monotonic() < deadline:
        try:
            _fetch(f"{address}/health")
            return
        except OSError:
            time.sleep(0.1)
    raise BundleError("The gateway didn't start")


def _fetch(address: str) -> str:
    with urllib.request.urlopen(address, timeout=5) as response:
        return str(response.read().decode())


def build(wheel: Path | None) -> None:
    """Build the runtime, and move it to where Tauri takes it from.

    It is built in another folder, so what works after the move doesn't depend on its place.

    Raises:
        BundleError: If a step fails, or if the runtime doesn't work.
    """
    RUNTIME.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=RUNTIME.parent) as name:
        folder = Path(name)
        wheel = wheel or build_wheel(folder)
        if errors := verify_wheel(wheel):
            raise BundleError("\n".join(errors))
        root = install_python(folder)
        install_hachi(root, wheel, folder)
        remove_unneeded(root)
        mark_runtime(root)
        compile_sources(root)
        if RUNTIME.exists():
            shutil.rmtree(RUNTIME)
        root.rename(RUNTIME)
    verify_runtime(RUNTIME)
    size = sum(path.stat().st_size for path in RUNTIME.rglob("*") if path.is_file())
    print(f"Built {RUNTIME} ({size / 1e6:.0f} MB)")


def sign() -> None:
    """Sign the runtime with the identity that Tauri signs the app with, and try it again.

    Only macOS asks for a signature on each program and library in an app.

    Raises:
        BundleError: If there is no runtime, or if it doesn't work once it is signed.
    """
    if not RUNTIME.is_dir():
        raise BundleError("There is no runtime. Run `bundle_runtime.py build` first.")
    if sys.platform == "darwin":
        sign_runtime(RUNTIME, os.environ.get("APPLE_SIGNING_IDENTITY", AD_HOC))
    verify_runtime(RUNTIME)


def main() -> int:
    """Run the command that the arguments name."""
    parser = argparse.ArgumentParser(description="Build the Python runtime of the desktop app.")
    commands = parser.add_subparsers(dest="command", required=True)
    build_parser = commands.add_parser("build", help="build the runtime")
    build_parser.add_argument("--wheel", type=Path, help="use this wheel instead of building one")
    commands.add_parser("sign", help="sign the runtime that is there")
    arguments = parser.parse_args()
    try:
        if arguments.command == "build":
            build(arguments.wheel and arguments.wheel.resolve())
        else:
            sign()
    except BundleError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
