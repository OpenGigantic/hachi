"""The script that builds the Python runtime of the desktop app."""

from __future__ import annotations

import plistlib
import stat
import sys
from pathlib import Path

import pytest

from desktop.scripts import bundle_runtime

LIBRARY = Path(bundle_runtime.LIBRARY)


def _create(root: Path, *names: str | Path) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def _files(root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()}


def test_only_what_the_app_needs_stays_in_the_runtime(tmp_path: Path) -> None:
    needed = {
        f"{LIBRARY}/LICENSE.txt",
        f"{LIBRARY}/os.py",
        f"{LIBRARY}/site-packages/hachi/__main__.py",
        f"{LIBRARY}/site-packages/pipeline/__init__.py",
    }
    _create(
        tmp_path,
        *needed,
        "include/python3.12/Python.h",
        "lib/libpython3.12.dylib",
        "lib/tk9.0/tk.tcl",
        LIBRARY / "ensurepip/__init__.py",
        LIBRARY / "lib-dynload/_tkinter.cpython-312-darwin.so",
        LIBRARY / "site-packages/pip/__main__.py",
        LIBRARY / "site-packages/pip-26.1.dist-info/METADATA",
        LIBRARY / "site-packages/hachi_og-0.4.1.dist-info/direct_url.json",
        "bin/pip3",
        "bin/python3.12",
    )
    (tmp_path / "bin/python3").symlink_to("python3.12")

    bundle_runtime.remove_unneeded(tmp_path)

    assert _files(tmp_path) == needed | {"bin/python3"}
    assert not (tmp_path / "bin/python3").is_symlink()


@pytest.mark.parametrize(
    ("flags", "is_found"),
    [
        pytest.param(b"\x01\0\0\0", False, id="never compared with the source"),
        pytest.param(b"\x03\0\0\0", True, id="compared by hash"),
        pytest.param(b"\0\0\0\0", True, id="compared by time"),
    ],
)
def test_modules_that_python_would_check_are_found(
    tmp_path: Path, flags: bytes, is_found: bool
) -> None:
    _create(tmp_path, "module.py", "__pycache__/module.cpython-312.pyc")
    (tmp_path / "__pycache__/module.cpython-312.pyc").write_bytes(b"\xcb\r\r\n" + flags)

    assert bundle_runtime.find_uncompiled(tmp_path) == [tmp_path / "module.py"] * is_found


def test_a_module_that_was_not_compiled_is_found(tmp_path: Path) -> None:
    _create(tmp_path, "module.py")

    assert bundle_runtime.find_uncompiled(tmp_path) == [tmp_path / "module.py"]


def test_native_code_is_found_by_its_content(tmp_path: Path) -> None:
    (tmp_path / "python3").write_bytes(b"\xcf\xfa\xed\xfe and more")
    (tmp_path / "universal.so").write_bytes(b"\xca\xfe\xba\xbe and more")
    (tmp_path / "script.so").write_text("#!/bin/sh\n")
    _create(tmp_path, "empty.dylib")

    names = [path.name for path in bundle_runtime.find_native_code(tmp_path)]

    assert names == ["python3", "universal.so"]


def test_only_an_ad_hoc_signed_python_may_load_code_of_others() -> None:
    entitlements = str(bundle_runtime.ENTITLEMENTS)

    def is_entitled(name: str, identity: str) -> bool:
        return entitlements in map(str, bundle_runtime.codesign_command(Path(name), identity))

    assert is_entitled("bin/python3", "-")
    assert not is_entitled("lib/module.so", "-")
    assert not is_entitled("bin/python3", "Developer ID Application: Someone (TEAM)")


def test_the_runtime_gets_one_entitlement() -> None:
    granted = plistlib.loads(bundle_runtime.ENTITLEMENTS.read_bytes())

    assert granted == {"com.apple.security.cs.disable-library-validation": True}


def test_only_a_real_identity_gets_a_timestamp() -> None:
    path = Path("bin/python3")

    assert "--timestamp" not in bundle_runtime.codesign_command(path, "-")
    assert "--timestamp" in bundle_runtime.codesign_command(path, "Developer ID Application: X")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no write permission bits")
def test_a_read_only_folder_becomes_writable_again(tmp_path: Path) -> None:
    root = tmp_path / "runtime"
    _create(root, "bin/python3")
    (root / "bin/python3").chmod(0o755)

    def modes() -> list[int]:
        return [stat.S_IMODE(path.stat().st_mode) for path in (root, *sorted(root.rglob("*")))]

    before = modes()
    with pytest.raises(RuntimeError), bundle_runtime.read_only(root):
        assert not any(mode & 0o222 for mode in modes())
        raise RuntimeError

    assert modes() == before


def test_a_failed_command_is_reported_with_its_output() -> None:
    script = "print('what went wrong'); raise SystemExit(3)"

    with pytest.raises(bundle_runtime.BundleError, match="what went wrong"):
        bundle_runtime.run([sys.executable, "-c", script])
