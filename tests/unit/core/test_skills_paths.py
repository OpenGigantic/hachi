"""The skills package finds the skills and packs that ship inside the hachi package."""

import importlib.resources
import json
from pathlib import Path

import pytest

from hachi.core.skills._bundled_packs import _bundled_packs_root
from hachi.core.skills._skill_packs import _default_skills_root, hash_skill

HACHI = Path(__file__).resolve().parents[3] / "src" / "hachi"


def test_default_skills_root_is_the_bundled_default_skills_folder() -> None:
    root = _default_skills_root()

    assert root.resolve() == (HACHI / "default_skills").resolve()
    assert (root / "manifest.json").is_file()


def test_bundled_packs_root_falls_back_to_the_packs_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(package: str) -> Path:
        raise ModuleNotFoundError(package)

    monkeypatch.setattr(importlib.resources, "files", unavailable)

    assert _bundled_packs_root().resolve() == (HACHI / "packs").resolve()


def test_the_list_of_versions_has_every_bundled_skill() -> None:
    """Without its hash in the list, no later version could update a skill that people have."""
    root = HACHI / "default_skills"
    versions = json.loads((root / "versions.json").read_text(encoding="utf-8"))
    current = {
        file.relative_to(root).as_posix(): hash_skill(file.read_bytes())
        for file in root.rglob("*.og")
    }

    missing = {
        name: found for name, found in current.items() if found not in versions.get(name, ())
    }

    assert missing == {}, "Add these hashes to src/hachi/default_skills/versions.json"
