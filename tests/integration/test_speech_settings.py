"""The Voice page shows where speech goes, and keeps an address and its key together."""

from __future__ import annotations

import tomllib
from typing import Any

import pytest

from hachi.core.config import get_hachi_paths, load_effective_config
from hachi.core.providers.speech import build_stt_provider, build_tts_provider
from tests.integration.gateway_restarts import run_gateway
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

OLD = "https://9.9.9.9/v1"
NEW = "https://8.8.8.8/v1"
SAVED = f"""[voice]
stt_base_url = "{OLD}"
stt_api_key_env = "MY_STT"
tts_base_url = "{OLD}"
tts_api_key_env = "MY_TTS"
elevenlabs_api_key_env = "MY_ELEVEN"
"""


@pytest.fixture(autouse=True)
def _keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_STT", "stt-secret")
    monkeypatch.setenv("MY_TTS", "tts-secret")


def _saved_voice() -> dict[str, Any]:
    settings = tomllib.loads(get_hachi_paths().global_config_toml.read_text(encoding="utf-8"))
    return dict(settings.get("voice", {}))


def test_the_page_gets_the_addresses_and_the_names_of_the_keys(chosen: ModelServer) -> None:
    """BB-623: the page showed empty fields, so nobody could see or clear a saved address."""
    configure(chosen, "openai-compatible", "mine", more=SAVED)

    with run_gateway() as gateway:
        answer = gateway.http.get("/voice/config")

    shown = answer.json()
    assert (shown["stt_base_url"], shown["stt_api_key_env"]) == (OLD, "MY_STT")
    assert (shown["tts_base_url"], shown["tts_api_key_env"]) == (OLD, "MY_TTS")
    assert shown["elevenlabs_api_key_env"] == "MY_ELEVEN"
    assert (shown["stt_server"], shown["tts_server"]) == (OLD, OLD)
    assert (shown["stt_model"], shown["tts_model"]) == (None, None)
    assert "secret" not in answer.text


def test_a_key_in_the_place_of_a_name_is_not_shown(chosen: ModelServer) -> None:
    voice = '[voice]\ntts_api_key_env = "sk-secret"\n'
    configure(chosen, "openai-compatible", "mine", more=voice)

    with run_gateway() as gateway:
        shown = gateway.http.get("/voice/config").json()

    assert shown["tts_api_key_env"] == "***"


@pytest.mark.parametrize("direction", ["stt", "tts"])
@pytest.mark.parametrize("address", [NEW, "", None])
def test_another_address_does_not_get_the_key_of_the_old_one(
    chosen: ModelServer, direction: str, address: str | None
) -> None:
    """BB-623: the key for the old speech server went to the new one."""
    configure(chosen, "openai-compatible", "mine", more=SAVED)

    with run_gateway() as gateway:
        changed = gateway.http.put("/voice/config", json={f"{direction}_base_url": address})

    assert changed.status_code == 200, changed.text
    voice = _saved_voice()
    assert voice.get(f"{direction}_base_url") == (address or None)
    assert f"{direction}_api_key_env" not in voice
    other = "tts" if direction == "stt" else "stt"
    assert (voice[f"{other}_base_url"], voice[f"{other}_api_key_env"]) == (
        OLD,
        f"MY_{other.upper()}",
    )
    assert changed.json()[f"{direction}_base_url"] == (address or None)
    assert changed.json()[f"{direction}_api_key_env"] is None


def test_an_address_and_the_name_of_its_key_can_be_saved_together(chosen: ModelServer) -> None:
    configure(chosen, "openai-compatible", "mine", more=SAVED)
    pair = {"tts_base_url": NEW, "tts_api_key_env": "MY_STT"}

    with run_gateway() as gateway:
        changed = gateway.http.put("/voice/config", json=pair).json()
        same = gateway.http.put("/voice/config", json={"tts_base_url": f"{NEW}/"}).json()

    assert (changed["tts_server"], changed["tts_api_key_env"]) == (NEW, "MY_STT")
    assert same["tts_api_key_env"] == "MY_STT"


def test_the_key_of_an_address_in_the_environment_stays_with_it(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-623: a new address on the page got the key that belongs to HACHI_TTS_BASE_URL."""
    configure(chosen, "openai-compatible", "mine")
    for direction in ("STT", "TTS"):
        monkeypatch.setenv(f"HACHI_{direction}_BASE_URL", OLD)
        monkeypatch.setenv(f"HACHI_{direction}_API_KEY", "key-in-the-environment")

    with run_gateway() as gateway:
        before = gateway.http.get("/voice/config").json()
        after = gateway.http.put(
            "/voice/config", json={"stt_base_url": NEW, "tts_base_url": NEW}
        ).json()

    voice = load_effective_config().voice
    assert build_stt_provider(voice).capabilities() == set()
    assert build_tts_provider(voice).capabilities() == set()
    assert (before["stt_server"], before["tts_server"]) == (OLD, OLD)
    assert (after["stt_server"], after["tts_server"]) == (None, None)


@pytest.mark.parametrize(
    ("path", "change"),
    [
        ("/voice/config", {"elevenlabs_voice_id": "someone"}),
        ("/config/limits", {"daily_usd": 5}),
    ],
)
def test_a_save_of_something_else_keeps_what_the_environment_sets(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch, path: str, change: dict[str, object]
) -> None:
    """BB-624: any save wrote the default models, and HACHI_TTS_MODEL no longer counted."""
    configure(chosen, "openai-compatible", "mine", more='[voice]\ntts_provider = "openai"\n')
    for name in ("STT_MODEL", "TTS_MODEL", "TTS_VOICE"):
        monkeypatch.setenv(f"HACHI_{name}", f"my-{name}")

    with run_gateway() as gateway:
        gateway.http.put(path, json=change).raise_for_status()
        shown = gateway.http.get("/voice/config").json()

    voice = load_effective_config().voice
    assert build_stt_provider(voice).stt_model == "my-STT_MODEL"
    assert build_tts_provider(voice).tts_model == "my-TTS_MODEL"
    assert shown["tts_voice"] == "my-TTS_VOICE"


@pytest.mark.parametrize(
    "change",
    [
        {"stt_model": 5},
        {"tts_voice": ["nova"]},
        {"tts_provider": "another"},
        {"stt_api_key": "sk-secret"},
        {"tts_api_key_env": "sk-secret"},
        {"tts_base_url": "http://192.168.1.4/v1"},
    ],
)
def test_a_wrong_value_is_refused_and_not_saved(
    chosen: ModelServer, change: dict[str, object]
) -> None:
    """BB-625: a number as the model was saved, and Hachi couldn't read its settings after that."""
    configure(chosen, "openai-compatible", "mine", more=SAVED)
    before = get_hachi_paths().global_config_toml.read_text(encoding="utf-8")

    with run_gateway() as gateway:
        refused = gateway.http.put("/voice/config", json=change)

    assert refused.status_code in (400, 422), refused.text
    assert get_hachi_paths().global_config_toml.read_text(encoding="utf-8") == before
