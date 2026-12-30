"""Regression tests for .ogpack install staging and metadata serialization."""

from __future__ import annotations

import hashlib
import tomllib
from typing import TYPE_CHECKING

import pytest

from hachi.core.skills import install_ogpack_from_dir, list_ogpacks

if TYPE_CHECKING:
    from pathlib import Path


def test_failed_checksum_leaves_no_unverified_pack_files(tmp_path: Path) -> None:
    """A checksum mismatch must not leave tampered .og files in skills_dir/packs/<id>."""
    src = tmp_path / "src_pack"
    src.mkdir()
    (src / "evil.og").write_text("::node[x]\n::dense\nTampered.\n", encoding="utf-8")
    (src / "pack.toml").write_text(
        'id = "bad-pack"\n'
        'semver = "1.0.0"\n'
        "[sha256s]\n"
        '"evil.og" = "0000000000000000000000000000000000000000000000000000000000000000"\n',
        encoding="utf-8",
    )
    skills_dir = tmp_path / "skills"

    with pytest.raises(ValueError, match="integrity check failed"):
        install_ogpack_from_dir(src, skills_dir, confirm=False)

    assert not (skills_dir / "packs" / "bad-pack").exists()
    assert list_ogpacks(skills_dir) == []


def test_installed_meta_escapes_quotes_backslashes_and_newlines(tmp_path: Path) -> None:
    """Special characters in source/description/author produce valid .installed.toml."""
    src = tmp_path / "src_pack"
    src.mkdir()
    og_bytes = b"::node[hello]\n::dense\nHello.\n"
    (src / "hello.og").write_bytes(og_bytes)
    digest = hashlib.sha256(og_bytes).hexdigest()
    (src / "pack.toml").write_text(
        'id = "quote-pack"\n'
        'semver = "1.2.3"\n'
        'description = "Handles \\"quoted\\" text\\nand newlines"\n'
        'author = "Dev \\\\ Ops"\n'
        'scopes = ["fs.read"]\n'
        'fs_paths = ["docs", "reports/q4"]\n'
        "[sha256s]\n"
        f'"hello.og" = "{digest}"\n',
        encoding="utf-8",
    )
    skills_dir = tmp_path / "skills"

    manifest, files = install_ogpack_from_dir(
        src,
        skills_dir,
        source=r"C:\Users\alice\packs\quote-pack.ogpack",
        confirm=False,
    )
    assert files == ["hello.og"]
    assert manifest.id == "quote-pack"

    meta_path = skills_dir / "packs" / "quote-pack" / ".installed.toml"
    parsed = tomllib.loads(meta_path.read_text(encoding="utf-8"))
    assert parsed["source"] == r"C:\Users\alice\packs\quote-pack.ogpack"
    assert '"quoted"' in parsed["description"]
    assert parsed["author"] == "Dev \\ Ops"
    assert parsed["fs_paths"] == ["docs", "reports/q4"]

