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


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_an_open_chat_stays_with_its_server_when_a_folder_is_changed(
    settings: Path, tmp_path: Path, chosen: ModelServer, decoy: ModelServer, method: str
) -> None:
    """The change starts every open chat again, and that used Claude and no caps."""
    granted, other = (tmp_path / name for name in ("granted", "other"))
    for folder in (granted, other):
        folder.mkdir()
    set_tier("guided", granted)
    before = get_hachi_paths().permissions_file.read_text(encoding="utf-8")
    item = str((granted if method == "DELETE" else other).resolve())

    with run_gateway() as gateway:
        chat = gateway.open_session()
        gateway.say(chat, "hello")
        settings.write_text("[limits\n", encoding="utf-8")
        change = gateway.http.request(method, "/config/permissions/folders", json={"path": item})
        chosen.requests.clear()
        gateway.post(chat, "private text")

    assert [r for r in decoy.requests if "private text" in str(r["body"])] == []
    assert any("private text" in str(r["body"]) for r in chosen.requests)
    assert change.json()["code"] == "invalid_settings"
    assert get_hachi_paths().permissions_file.read_text(encoding="utf-8") == before


def test_the_settings_open_without_a_settings_file(decoy: ModelServer) -> None:
    file = get_hachi_paths().global_config_toml

    with run_gateway() as gateway:
        file.unlink(missing_ok=True)
        answers = [gateway.http.get(page) for page in PAGES]

    assert [answer.status_code for answer in answers] == [200] * len(PAGES)
