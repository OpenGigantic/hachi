"""What the tests about questions to files share."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.core.storage import CheckpointManager
from hachi.tools.file_query import register_file_query

_COUNT = re.compile(r"\([0-9]+ rows?\) ?|Only the first ")


@pytest.fixture
def ask(tmp_path: Path) -> Callable[..., str]:
    """Ask the tool about a table, and return what is below the names of its columns."""
    rules = tmp_path / "permissions.og"
    rules.write_text(generate_permissions_og("guided", custom_paths=[str(tmp_path)]), "utf-8")
    registry = ToolRegistry()
    register_file_query(registry, PermissionGate(rules), CheckpointManager(tmp_path / "undo"))

    def _ask(table: str, sql: str, **others: str) -> str:
        for name, text in {"data": table, **others}.items():
            (tmp_path / f"{name}.csv").write_text(text, "utf-8")
        arguments = {"path": str(tmp_path / "data.csv"), "sql": sql}
        answer = str(registry.execute(ToolCall(id="1", name="query_file", input=arguments)))
        if answer.startswith("Error"):
            return answer
        rows = answer.split("\n\n", 1)[1].splitlines()[1:]
        end, count = next((n, row) for n, row in enumerate(rows) if _COUNT.match(row))
        remark = _COUNT.sub("", count)
        is_about_values = any(each in remark for each in ("to_number", "to_date", "counted as 0"))
        return " / ".join([*rows[:end], *([remark] if is_about_values else [])])

    return _ask
