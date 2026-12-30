"""Speech sends audio and text only to a provider that the user chose (BB-1433).

The network is replaced: every request is answered here, and its address and key are kept.
"""

from __future__ import annotations

import re
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.config import get_hachi_paths, load_effective_config
from hachi.core.devices import SpeechToText, TextToSpeech
from hachi.core.llm import Capability, ToolCall
from hachi.core.providers import ProviderRegistry
from hachi.gateway import voice_endpoints
from hachi.gateway.orchestrator import AgentSession
from hachi.tools.voice_tools import register_voice_tools

OPENAI = ("api.openai.com", "openai-key")
OLLAMA_CHAT = '[provider]\nkind = "ollama"\nmodel = "llama3.1:8b"\n'
OPENAI_CHAT = (
    '[provider]\nkind = "openai-compatible"\nmodel = "gpt-4o"\napi_key_env = "OPENAI_API_KEY"\n'
)
PROXY = (
    'kind = "openai-compatible"\nmodel = "gpt-4o"\n'
    'base_url = "https://proxy.example/v1"\napi_key_env = "PROXY_KEY"\n'
)
OWN_ADDRESS = {
    "HACHI_STT_BASE_URL": "https://speech.example/v1",
    "HACHI_TTS_BASE_URL": "https://speech.example/v1",
}
OWN_KEYS = {"HACHI_STT_API_KEY": "speech-key", "HACHI_TTS_API_KEY": "speech-key"}
SPEECH_VARIABLES = (
    *OWN_ADDRESS,
    *OWN_KEYS,
    "HACHI_STT_MODEL",
    "HACHI_TTS_MODEL",
    "ANTHROPIC_API_KEY",
    "OPENAI_BASE_URL",
    "OLLAMA_HOST",
)


class Network:
    """Answers speech requests, and keeps the host and key of each one."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.last_body = b""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        bearer = request.headers.get("Authorization", "").removeprefix("Bearer ")
        # The address can be the one that the name was checked to have, so read the name.
        host = request.headers["Host"]
        self.sent.append((host, request.headers.get("xi-api-key") or bearer))
        self.last_body = request.read()
        if request.url.path.endswith("/transcriptions"):
            return httpx.Response(200, json={"text": "The meeting is at noon."})
        return httpx.Response(200, content=b"audio")


@pytest.fixture
def network(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> Network:
    """The network, with keys of OpenAI and ElevenLabs in the environment."""
    network = Network()
    client = httpx.Client(transport=httpx.MockTransport(network))
    monkeypatch.setattr("hachi.core.devices._voice._shared_http_client", client)
    monkeypatch.setattr("hachi.core.providers.speech._el_shared_client", client)
    public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    resolve = socket.getaddrinfo

    def _resolve(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        return resolve(host, *args, **kwargs) if host == "127.0.0.1" else public

    monkeypatch.setattr(socket, "getaddrinfo", _resolve)
    for name in SPEECH_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "eleven-key")
    monkeypatch.setenv("PROXY_KEY", "proxy-key")
    return network


def _save(settings: str) -> None:
    path = get_hachi_paths().global_config_toml
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(settings, encoding="utf-8")


def _use_tool(name: str, **arguments: str) -> str:
    registry = ToolRegistry()
    providers = ProviderRegistry.from_config(load_effective_config())
    register_voice_tools(registry, provider_registry=providers)
    return str(registry.execute(ToolCall(id="t1", name=name, input=arguments)))


def _recording(folder: Path) -> str:
    recording = folder / "note.mp3"
    recording.write_bytes(b"0" * 1_000)
    return str(recording)


# Every way that Hachi turns text into speech, and speech into text.
SPEAK: dict[str, Callable[[Path], object]] = {
    "speak_text": lambda folder: _use_tool("speak_text", text="Hi", path=str(folder / "o.mp3")),
    "speak": lambda _: voice_endpoints.speak("Hi"),
    "speak_stream": lambda _: list(voice_endpoints.speak_stream("Hi")[0]),
}
LISTEN: dict[str, Callable[[Path], object]] = {
    "transcribe_audio": lambda folder: _use_tool("transcribe_audio", path=_recording(folder)),
    "transcribe_and_summarize": lambda folder: _use_tool(
        "transcribe_and_summarize", path=_recording(folder)
    ),
    "transcribe": lambda _: voice_endpoints.transcribe(
        b"0" * 1_000, filename="note.mp3", content_type="audio/mpeg"
    ),
}


def _try_each(
    paths: dict[str, Callable[[Path], object]], folder: Path, network: Network
) -> tuple[dict[str, list[tuple[str, str]]], dict[str, str]]:
    """Return what each path sent, and what each path answered."""
    sent, answers = {}, {}
    for name, use in paths.items():
        network.sent.clear()
        try:
            answers[name] = str(use(folder))
        except voice_endpoints.VoiceConfigError as exc:
            answers[name] = str(exc)
        sent[name] = list(network.sent)
    return sent, answers


@pytest.mark.parametrize(
    ("settings", "environment"),
    [
        pytest.param("", {}, id="only-a-key-in-the-environment"),
        pytest.param("", {"OPENAI_BASE_URL": "https://proxy.example/v1"}, id="key-and-address"),
        pytest.param(
            '[voice]\nstt_provider = "openai"\ntts_provider = "openai"\ntts_voice = "nova"\n',
            {},
            id="the-defaults-that-a-save-writes",
        ),
        pytest.param("", OWN_ADDRESS, id="an-address-without-its-key"),
        pytest.param(
            '[voice]\nstt_base_url = "https://speech.example/v1"\n'
            'tts_base_url = "https://speech.example/v1"\n',
            {},
            id="a-saved-address-without-its-key",
        ),
    ],
)
def test_a_key_in_the_environment_does_not_choose_a_speech_provider(
    network: Network,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: str,
    environment: dict[str, str],
) -> None:
    """BB-1433: text and voice notes went to OpenAI, though the user had chosen Ollama."""
    _save(OLLAMA_CHAT + settings)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    spoken, speak_answers = _try_each(SPEAK, tmp_path, network)
    heard, listen_answers = _try_each(LISTEN, tmp_path, network)

    assert spoken == {name: [] for name in SPEAK}
    assert heard == {name: [] for name in LISTEN}
    for answer in speak_answers.values():
        assert "not configured" in answer and "tts_api_key_env" in answer
    for answer in listen_answers.values():
        assert "not configured" in answer and "stt_api_key_env" in answer
    assert voice_endpoints.voice_config()["configured"] is False


@pytest.mark.parametrize(
    ("settings", "environment", "receiver"),
    [
        pytest.param(OPENAI_CHAT, {}, OPENAI, id="openai-is-the-chat-provider"),
        pytest.param("", {}, OPENAI, id="no-settings-so-chat-uses-openai-too"),
        pytest.param(
            f"[provider]\n{PROXY}", {}, ("proxy.example", "proxy-key"), id="chat-goes-to-a-proxy"
        ),
        pytest.param(
            f"{OLLAMA_CHAT}[providers.second]\n{PROXY}",
            {},
            ("proxy.example", "proxy-key"),
            id="a-second-provider",
        ),
        pytest.param(
            OLLAMA_CHAT + '[voice]\nstt_api_key_env = "OPENAI_API_KEY"\n'
            'tts_api_key_env = "OPENAI_API_KEY"\n',
            {},
            OPENAI,
            id="the-key-is-named-under-voice",
        ),
        pytest.param(
            OLLAMA_CHAT, OWN_KEYS, ("api.openai.com", "speech-key"), id="a-key-only-for-speech"
        ),
        pytest.param(
            OPENAI_CHAT,
            {**OWN_KEYS, **OWN_ADDRESS},
            ("speech.example", "speech-key"),
            id="a-key-and-address-only-for-speech",
        ),
        pytest.param(
            OLLAMA_CHAT,
            {**OWN_KEYS, "OPENAI_BASE_URL": "https://proxy.example/v1"},
            ("proxy.example", "speech-key"),
            id="the-address-that-chat-would-use",
        ),
    ],
)
def test_speech_goes_to_the_provider_that_the_user_chose(
    network: Network,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: str,
    environment: dict[str, str],
    receiver: tuple[str, str],
) -> None:
    _save(settings)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    assert _try_each(SPEAK, tmp_path, network)[0] == {name: [receiver] for name in SPEAK}
    assert _try_each(LISTEN, tmp_path, network)[0] == {name: [receiver] for name in LISTEN}
    assert voice_endpoints.voice_config()["configured"] is True
    providers = ProviderRegistry.from_config(load_effective_config())
    assert providers.get_speech(Capability.TEXT_TO_SPEECH) is not None
    assert providers.get_speech(Capability.SPEECH_TO_TEXT) is not None


@pytest.mark.parametrize(
    "voice",
    [
        pytest.param(
            '[voice]\nstt_base_url = "https://speech.example/v1"\n'
            'tts_base_url = "https://speech.example/v1"\n',
            id="another-address",
        ),
        pytest.param(
            '[voice]\nstt_api_key_env = "UNSET_KEY"\ntts_api_key_env = "UNSET_KEY"\n',
            id="another-key-that-is-missing",
        ),
    ],
)
def test_the_chat_key_stays_with_the_chat_provider(
    network: Network, tmp_path: Path, voice: str
) -> None:
    """BB-1433: the key of one company went to the speech server of another."""
    _save(OPENAI_CHAT + voice)

    assert _try_each(SPEAK, tmp_path, network)[0] == {name: [] for name in SPEAK}
    assert _try_each(LISTEN, tmp_path, network)[0] == {name: [] for name in LISTEN}


@pytest.mark.parametrize("environment", [{}, OWN_KEYS])
def test_text_goes_to_elevenlabs_and_not_to_openai_when_it_is_chosen(
    network: Network, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, environment: dict[str, str]
) -> None:
    _save(OPENAI_CHAT + '[voice]\ntts_provider = "elevenlabs"\n')
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    receiver = ("api.elevenlabs.io", environment.get("HACHI_TTS_API_KEY", "eleven-key"))

    sent, answers = _try_each(SPEAK, tmp_path, network)

    assert sent == {"speak_text": [], "speak": [receiver], "speak_stream": [receiver]}
    assert 'tts_provider = "openai"' in answers["speak_text"]


def test_a_direction_without_a_server_says_what_to_set(network: Network, tmp_path: Path) -> None:
    """The key for listening doesn't make a server for speaking."""
    _save(OLLAMA_CHAT + '[voice]\nstt_api_key_env = "OPENAI_API_KEY"\n')

    sent, answers = _try_each(SPEAK, tmp_path, network)

    assert sent == {name: [] for name in SPEAK}
    assert all("tts_api_key_env" in answer for answer in answers.values())


def test_the_speech_key_stays_with_the_saved_provider(
    network: Network, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1433: a test of ElevenLabs in the web settings sent it the key for OpenAI."""
    _save(OLLAMA_CHAT)
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    monkeypatch.setenv("HACHI_TTS_API_KEY", "speech-key")

    with pytest.raises(voice_endpoints.VoiceConfigError, match="elevenlabs_api_key_env"):
        voice_endpoints.speak("Hi", provider="elevenlabs")

    assert network.sent == []


def test_a_session_keeps_speech_from_a_provider_that_nobody_chose(
    network: Network, tmp_path: Path, boot: Callable[[], AgentSession]
) -> None:
    _save(OLLAMA_CHAT)
    call = ToolCall(id="t1", name="transcribe_audio", input={"path": _recording(tmp_path)})

    boot().loop.registry.execute(call)

    assert ("api.openai.com", "openai-key") not in network.sent


def test_the_environment_alone_gives_speech_only_its_own_key(network: Network) -> None:
    assert not SpeechToText.from_env().is_configured()
    assert not TextToSpeech.from_env().is_configured()


@pytest.mark.parametrize("content_type", ["audio/webm", "audio/webm;codecs=opus"])
def test_a_recording_keeps_the_name_of_its_format(network: Network, content_type: str) -> None:
    """BB-1486: a browser names the codec too, and the server then got a WebM file as .wav."""
    _save(OPENAI_CHAT)

    voice_endpoints.transcribe(b"0" * 1_000, filename="a.webm", content_type=content_type)

    assert re.search(rb'filename="[^"]+\.webm"', network.last_body)
