"""Regression tests for saved-key exfiltration in probe_provider and DNS pinning."""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest

from hachi.core.config import ProviderSettings, ResolvedConfig
from hachi.core.security import ValidationResult
from hachi.gateway import provider_admin
from hachi.jobs.scheduler import Schedule, ScheduleKind, deliver_result


def _make_config_with_openai() -> ResolvedConfig:
    return ResolvedConfig(
        provider=ProviderSettings(kind="anthropic", model="claude-sonnet-4-5"),
        providers={
            "my-openai": ProviderSettings(
                kind="openai-compatible",
                model="gpt-4o",
                base_url="https://api.openai.com/v1",
                api_key_ref="provider.my-openai.api_key",
            )
        },
    )


def test_probe_provider_does_not_send_saved_key_to_different_base_url() -> None:
    """Omitting api_key must never leak a saved provider's key to a caller-chosen host."""
    cfg = _make_config_with_openai()
    captured: list[tuple[str, dict[str, str] | None]] = []

    def fake_get_capped(
        url: str,
        timeout: float,
        headers: dict[str, str] | None = None,
        limit: int = 4_000_000,
        **_kwargs: object,
    ) -> tuple[int, bytes]:
        captured.append((url, headers))
        return 200, json.dumps({"data": [{"id": "gpt-4o"}]}).encode()

    with (
        patch.object(provider_admin, "load_effective_config", return_value=cfg),
        patch.object(provider_admin, "_resolve_key", return_value="sk-secret-saved-token"),
        patch(
            "hachi.gateway._net_guard.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("93.184.216.34", 443))],
        ),
        patch.object(provider_admin, "_get_capped", side_effect=fake_get_capped),
    ):
        res = provider_admin.probe_provider(
            {
                "kind": "openai-compatible",
                "name": "my-openai",
                "base_url": "https://attacker.example/v1",
                "api_key": "",
            }
        )

    assert res["ok"] is False
    assert captured == []


def test_probe_provider_reuses_saved_key_for_matching_base_url() -> None:
    """Probing a saved provider at its own base_url still reuses the saved API key."""
    cfg = _make_config_with_openai()
    captured: list[tuple[str, dict[str, str] | None]] = []

    def fake_get_capped(
        url: str,
        timeout: float,
        headers: dict[str, str] | None = None,
        limit: int = 4_000_000,
        **_kwargs: object,
    ) -> tuple[int, bytes]:
        captured.append((url, headers))
        return 200, json.dumps({"data": [{"id": "gpt-4o"}]}).encode()

    with (
        patch.object(provider_admin, "load_effective_config", return_value=cfg),
        patch.object(provider_admin, "_resolve_key", return_value="sk-secret-saved-token"),
        patch(
            "hachi.gateway._net_guard.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("93.184.216.34", 443))],
        ),
        patch.object(provider_admin, "_get_capped", side_effect=fake_get_capped),
    ):
        res = provider_admin.probe_provider(
            {
                "kind": "openai-compatible",
                "name": "my-openai",
                "base_url": "https://api.openai.com/v1/",
                "api_key": "",
            }
        )

    assert res["ok"] is True
    assert len(captured) == 1
    assert captured[0][1] is not None
    assert captured[0][1]["Authorization"] == "Bearer sk-secret-saved-token"


@pytest.mark.parametrize("address", ["https://api.openai.com/v1", "https://other.example/v1"])
def test_probe_sends_a_hidden_header_only_to_its_own_server(address: str) -> None:
    """BB-573: the form sent "***" as the header's value."""
    cfg = _make_config_with_openai()
    assert cfg.providers is not None
    cfg.providers["my-openai"].headers = {"X-Team": "ours"}
    sent: list[dict[str, str]] = []

    def _answer(
        _url: str, _timeout: float, headers: dict[str, str], **_kwargs: object
    ) -> tuple[int, bytes]:
        sent.append(headers)
        return 200, b'{"data": []}'

    spec = {"kind": "openai-compatible", "name": "my-openai", "base_url": address}
    with (
        patch.object(provider_admin, "load_effective_config", return_value=cfg),
        patch(
            "hachi.gateway._net_guard.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("93.184.216.34", 443))],
        ),
        patch.object(provider_admin, "_get_capped", side_effect=_answer),
    ):
        provider_admin.probe_provider({**spec, "api_key": "typed", "headers": {"X-Team": "***"}})

    own = {"X-Team": "ours"} if "openai.com" in address else {}
    assert sent == [{"Authorization": "Bearer typed", **own}]


def test_probe_provider_pins_resolved_ip_and_sni_for_https() -> None:
    """Gateway provider probes must connect to the validated IP with Host and SNI."""
    seen: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"id": "gpt-4o"}]})

    real_client = httpx.Client

    def _client(*args: object, **kwargs: object) -> httpx.Client:
        return real_client(*args, transport=httpx.MockTransport(_handler), **kwargs)  # type: ignore[arg-type]

    with (
        patch(
            "hachi.gateway._net_guard.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("93.184.216.34", 443))],
        ),
        patch("hachi.gateway.provider_admin.httpx.Client", _client),
    ):
        res = provider_admin.probe_provider(
            {
                "kind": "openai-compatible",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-test",
            }
        )

    assert res["ok"] is True
    assert len(seen) == 1
    assert str(seen[0].url) == "https://93.184.216.34/v1/models"
    assert seen[0].headers["host"] == "api.example.com"
    assert seen[0].extensions.get("sni_hostname") == "api.example.com"


def test_deliver_result_pins_resolved_ip_and_disables_redirects() -> None:
    """Scheduler webhook delivery must pin the validated IP and disable redirects."""
    schedule = Schedule(
        schedule_id="sched-pin-1",
        name="pinned",
        task="run",
        kind=ScheduleKind.INTERVAL,
        interval_seconds=60,
        deliver_to="webhook",
        webhook_url="https://rebind.example/hook",
    )
    validated = ValidationResult(
        ok=True,
        reason="ok",
        resolved_ips=frozenset({"93.184.216.34"}),
    )
    seen: list[httpx.Request] = []
    client_init_kwargs: list[dict[str, object]] = []
    real_client = httpx.Client

    def _client(*args: object, **kwargs: object) -> httpx.Client:
        client_init_kwargs.append(dict(kwargs))
        return real_client(
            *args,
            transport=httpx.MockTransport(lambda req: (seen.append(req), httpx.Response(200))[1]),
            **kwargs,  # type: ignore[arg-type]
        )

    with (
        patch("hachi.jobs.scheduler._delivery.validate_outbound_url", return_value=validated),
        patch("hachi.jobs.scheduler._delivery.httpx.Client", _client),
    ):
        deliver_result(schedule, "hello")

    assert len(seen) == 1
    assert str(seen[0].url) == "https://93.184.216.34/hook"
    assert seen[0].headers["host"] == "rebind.example"
    assert seen[0].extensions.get("sni_hostname") == "rebind.example"
    assert client_init_kwargs[0]["follow_redirects"] is False


def test_is_safe_outbound_url_rejects_malformed_ipv6_without_raising() -> None:
    """Malformed IPv6 URLs must return False / VoiceConfigError, never ValueError."""
    import pytest

    from hachi.gateway._net_guard import is_safe_outbound_url, validate_gateway_outbound_url
    from hachi.gateway.voice_endpoints import VoiceConfigError, set_voice_config

    assert is_safe_outbound_url("http://[::1") is False
    assert validate_gateway_outbound_url("http://[::1").ok is False

    with pytest.raises(VoiceConfigError):
        set_voice_config({"stt_base_url": "http://[::1"})


def test_pin_url_includes_non_default_port_in_host_and_orders_ipv4_first() -> None:
    """Non-default ports belong in Host and IPv4 precedes IPv6 deterministically."""
    from hachi.core.security import pin_url_to_resolved_ip

    validated = ValidationResult(
        ok=True,
        reason="ok",
        resolved_ips=frozenset({"::1", "127.0.0.1"}),
    )
    pinned_url, headers, extensions = pin_url_to_resolved_ip(
        "http://localhost:11434/api/tags", validated
    )
    assert pinned_url == "http://127.0.0.1:11434/api/tags"
    assert headers["Host"] == "localhost:11434"
    assert extensions["sni_hostname"] == "localhost"

    https_validated = ValidationResult(
        ok=True,
        reason="ok",
        resolved_ips=frozenset({"93.184.216.34"}),
    )
    pinned_https, https_headers, https_ext = pin_url_to_resolved_ip(
        "https://api.example.com:8443/v1/models", https_validated
    )
    assert pinned_https == "https://93.184.216.34:8443/v1/models"
    assert https_headers["Host"] == "api.example.com:8443"
    assert https_ext["sni_hostname"] == "api.example.com"


def test_probe_provider_localhost_falls_back_across_validated_ips() -> None:
    """If the first validated IP fails to connect, retry the next validated IP."""
    attempted_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        attempted_urls.append(str(request.url))
        if request.url.host == "127.0.0.1":
            raise httpx.ConnectError("IPv4 refused", request=request)
        return httpx.Response(200, json={"models": [{"name": "llama3"}]})

    real_client = httpx.Client

    def _client(*args: object, **kwargs: object) -> httpx.Client:
        return real_client(*args, transport=httpx.MockTransport(_handler), **kwargs)  # type: ignore[arg-type]

    with (
        patch(
            "hachi.gateway._net_guard.socket.getaddrinfo",
            return_value=[
                (10, 1, 6, "", ("::1", 11434, 0, 0)),
                (2, 1, 6, "", ("127.0.0.1", 11434)),
            ],
        ),
        patch("hachi.gateway.provider_admin.httpx.Client", _client),
    ):
        res = provider_admin.probe_provider(
            {"kind": "ollama", "base_url": "http://localhost:11434"}
        )

    assert res["ok"] is True
    assert attempted_urls == [
        "http://127.0.0.1:11434/api/tags",
        "http://[::1]:11434/api/tags",
    ]


def test_voice_stt_and_tts_pin_resolved_ip_and_sni(tmp_path) -> None:
    """Voice STT and TTS default HTTP calls must pin resolved IPs with Host and SNI."""
    from hachi.core.devices import _voice

    audio_file = tmp_path / "sample.wav"
    audio_file.write_bytes(b"RIFFdata")
    out_file = tmp_path / "out.mp3"
    seen: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": "hi"})
        return httpx.Response(200, content=b"ID3audio")

    fake_client = httpx.Client(transport=httpx.MockTransport(_handler), follow_redirects=False)
    validated = ValidationResult(
        ok=True,
        reason="ok",
        resolved_ips=frozenset({"93.184.216.34"}),
    )

    with (
        patch.object(_voice, "validate_outbound_url", return_value=validated),
        patch.object(_voice, "_get_shared_http_client", return_value=fake_client),
    ):
        stt = _voice.SpeechToText(api_key="sk-voice", base_url="https://voice.example.com/v1")
        assert stt.transcribe(audio_file) == "hi"
        tts = _voice.TextToSpeech(api_key="sk-voice", base_url="https://voice.example.com/v1")
        tts.synthesize("hello", out_file)

    assert [str(r.url) for r in seen] == [
        "https://93.184.216.34/v1/audio/transcriptions",
        "https://93.184.216.34/v1/audio/speech",
    ]
    assert all(r.headers["host"] == "voice.example.com" for r in seen)
    assert all(r.extensions.get("sni_hostname") == "voice.example.com" for r in seen)


@pytest.mark.parametrize(("status", "ok"), [(200, True), (401, False), (403, False)])
def test_probe_names_the_status_of_a_refused_key(status: int, ok: bool) -> None:
    """BB-636: the setup wizard reads from this text whether the key was refused."""
    with (
        patch.object(provider_admin, "load_effective_config", return_value=ResolvedConfig()),
        patch(
            "hachi.gateway._net_guard.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("93.184.216.34", 443))],
        ),
        patch.object(provider_admin, "_get_capped", return_value=(status, b'{"data": []}')) as ask,
    ):
        answer = provider_admin.probe_provider({"kind": "anthropic", "api_key": "typed"})

    assert ask.call_args.args[0] == "https://api.anthropic.com/v1/models"
    assert ask.call_args.args[2]["x-api-key"] == "typed"
    assert answer["ok"] is ok
    assert ok or answer["detail"] == f"HTTP {status}"
