"""SkillEngine.search orders tied results the same way in every process (BB-187)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING

from hachi.og_engine.engine import SkillEngine

if TYPE_CHECKING:
    from pathlib import Path

# Twelve skills that match "deploy" equally: same keyword, same token count, same priority.
NAMES = [f"skill_{letter}" for letter in "kdhalbgjecfi"]


def _write_library(skills_dir: Path) -> None:
    skills_dir.mkdir()
    nodes = "\n".join(
        f"::node[{name}]\n->[:role=skill]\n->[:keywords=deploy]\n::dense\n{name}\n"
        for name in NAMES
    )
    (skills_dir / "tied.og").write_text(nodes, encoding="utf-8")


def test_tied_results_are_ordered_by_qualified_id(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    _write_library(skills_dir)
    engine = SkillEngine()
    engine.load_directory(skills_dir)

    names = [hit["name"] for hit in engine.search("deploy")]

    assert names == sorted(NAMES)


_SEARCH = """
import json, sys
from pathlib import Path
from hachi.og_engine.engine import SkillEngine
engine = SkillEngine()
engine.load_directory(Path(sys.argv[1]))
print(json.dumps([hit["name"] for hit in engine.search("deploy")]))
"""


def test_tied_results_do_not_depend_on_the_hash_seed(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    _write_library(skills_dir)

    orders = set()
    for seed in ("0", "1", "2", "3"):
        result = subprocess.run(
            [sys.executable, "-c", _SEARCH, str(skills_dir)],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "PYTHONHASHSEED": seed},
        )
        orders.add(tuple(json.loads(result.stdout)))

    assert len(orders) == 1, f"search order changed with the hash seed: {orders}"
