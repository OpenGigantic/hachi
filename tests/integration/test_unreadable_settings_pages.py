"""The web UI says that the settings file can't be read, and never shows made-up settings."""

from __future__ import annotations

from pathlib import Path

import pytest

from hachi.core.config import get_hachi_paths
from tests.integration.gateway_restarts import run_gateway, set_tier
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

PAGES = ("/config", "/config/providers", "/config/routing", "/spend/daily", "/voice/config")


@pytest.fixture
def settings(chosen: ModelServer) -> Path:
    """The settings file of a person who chose their own server."""
    configure(chosen, "openai-compatible", "mine")
    return get_hachi_paths().global_config_toml


def test_each_page_gets_the_reason_until_the_file_is_fixed(settings: Path) -> None:
    """BB-639: the pages showed Claude and no caps, which nobody had chosen."""
    good = settings.read_text(encoding="utf-8")
    broken = f"[limits\n{good}"

    with run_gateway() as gateway:
        settings.write_text(broken, encoding="utf-8")
        answers = [gateway.http.get(page) for page in PAGES]
        answers.append(
            gateway.http.put("/config/memory", json={"memory": {"enable_semantic_memory": False}})
        )
        after = settings.read_text(encoding="utf-8")
        settings.write_text(good, encoding="utf-8")
        fixed = [gateway.http.get(page) for page in PAGES]

    assert [answer.json().get("code") for answer in answers] == ["invalid_settings"] * 6
    assert all(f"{settings}: " in answer.json()["message"] for answer in answers)
    assert after == broken
    assert [answer.status_code for answer in fixed] == [200] * 5


def test_a_folder_can_be_taken_back_while_the_file_is_broken(
    settings: Path, tmp_path: Path
) -> None:
    set_tier("guided", tmp_path)

    with run_gateway() as gateway:
        settings.write_text("[limits\n", encoding="utf-8")
        removed = gateway.http.request(
            "DELETE", "/config/permissions/folders", json={"path": str(tmp_path.resolve())}
        )

    assert removed.status_code == 200, removed.text
    assert removed.json()["granted"]["folders"] == []
