"""The settings that the code reads by name are settings that a person can set, and back."""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from hachi.core.config import ProviderSettings, ResolvedConfig
from hachi.core.llm import create_llm_client

_MODELS = Path(inspect.getfile(ResolvedConfig))
_SOURCE = _MODELS.parents[2]

# Settings that are saved and documented, but that nothing reads. Don't add to this list:
# a setting that does nothing misleads the person who sets it.
_READ_BY_NOTHING = {
    "agent.temperature",
    "files.scan_hook",
    "files.storage_backend",
    "jobs.worker_count",
    "meta.imported_from_legacy",
    "permissions.ask_before.delete_files",
    "permissions.ask_before.network_egress",
    "permissions.ask_before.spend_over_threshold",
}


class _Recorder(dict[str, Any]):
    """Settings that remember which of them were read."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.read: set[str] = set()

    def get(self, key: str, default: Any = None) -> Any:
        self.read.add(key)
        return super().get(key, default)


@pytest.mark.usefixtures("anthropic_test_key")
@pytest.mark.parametrize("kind", ["anthropic", "openai-compatible", "ollama", "groq"])
def test_every_provider_setting_that_is_read_can_be_set(kind: str) -> None:
    """BB-377: ``provider.stream_usage`` was read, and dropped from the settings file."""
    settings = _Recorder(kind=kind, model="m", api_key_env="UNSET_KEY", base_url="http://localhost")

    create_llm_client(settings)

    assert settings.read <= set(ProviderSettings.model_fields)


def test_every_section_that_the_gateway_reads_can_be_set() -> None:
    """BB-377: ``[eval_reports]`` was read, and dropped from the settings file."""
    read = {
        node.args[0].value
        for name in ("orchestrator.py", "shared_services.py")
        for node in ast.walk(ast.parse((_SOURCE / "gateway" / name).read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "config.get"
        and isinstance(node.args[0], ast.Constant)
    }

    assert "limits" in read
    assert read <= set(ResolvedConfig.model_fields)


def test_no_new_setting_is_read_by_nothing() -> None:
    """Looks for each setting's name in the code, so a common name can hide an unused one."""
    code = "\n".join(
        path.read_text(encoding="utf-8") for path in _SOURCE.rglob("*.py") if path != _MODELS
    )

    unread = {
        name
        for name in _setting_names(ResolvedConfig)
        if not re.search(rf'\.{name.rpartition(".")[2]}\b|"{name.rpartition(".")[2]}"', code)
    }

    assert unread == _READ_BY_NOTHING


def _setting_names(section: type[BaseModel], prefix: str = "") -> list[str]:
    names: list[str] = []
    for name, field in section.model_fields.items():
        if isinstance(field.annotation, type) and issubclass(field.annotation, BaseModel):
            names += _setting_names(field.annotation, f"{prefix}{name}.")
        else:
            names.append(f"{prefix}{name}")
    return names
