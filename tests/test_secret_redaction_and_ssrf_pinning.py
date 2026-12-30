"""Regression tests for SQLite/log secret redaction and outbound SSRF pinning (BB-367)."""

from __future__ import annotations

import base64
import json
import logging
import socket
import sqlite3
import threading
from typing import TYPE_CHECKING, Any

import httpx

import hachi.tools.vision_tools as vt
from hachi.core.mcp._client import HttpTransport, SseTransport
from hachi.core.obs.logging_setup import HachiJsonFormatter
from hachi.core.security import ValidationResult
from hachi.core.sessions import SessionStore
from hachi.core.skills import install_pack
from hachi.gateway.mcp_registration import remote_url_error

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_FAKE_ANTHROPIC_KEY = "sk-ant-api03-" + "A" * 40
_FAKE_GITHUB_PAT = "ghp_" + "B" * 36
_FAKE_AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


class TestSessionStoreSecretRedaction:
    """SessionStore must redact secrets before persisting transcripts and interactions."""

    def test_log_message_redacts_secrets_in_sqlite(self, tmp_path: Path) -> None:
        db_path = tmp_path / "sessions.db"
        store = SessionStore(db_path=db_path)
        try:
            sid = store.start_session(model="test-model")
            store.log_message(
                sid,
                "user",
                f"Here is my key {_FAKE_ANTHROPIC_KEY} and token {_FAKE_GITHUB_PAT}",
            )
            store.flush_sync()
        finally:
            store.shutdown()

        conn = sqlite3.connect(db_path)
        try:
            row = conn.execute("SELECT content FROM messages").fetchone()
            assert row is not None
            stored = str(row[0])
            assert _FAKE_ANTHROPIC_KEY not in stored
            assert _FAKE_GITHUB_PAT not in stored
            assert "[REDACTED" in stored
        finally:
            conn.close()

    def test_log_message_redacts_secret_crossing_truncation_boundary(self, tmp_path: Path) -> None:
        db_path = tmp_path / "sessions.db"
        store = SessionStore(db_path=db_path)
        try:
            sid = store.start_session(model="test-model")
            store.log_message(sid, "user", "a" * 49_990 + _FAKE_ANTHROPIC_KEY)
            store.flush_sync()
        finally:
            store.shutdown()

        conn = sqlite3.connect(db_path)
        try:
            row = conn.execute("SELECT content FROM messages").fetchone()
            assert row is not None
            stored = str(row[0])
            assert _FAKE_ANTHROPIC_KEY[:10] not in stored
            assert "[REDACTED" in stored
            assert len(stored) <= 50_000
        finally:
            conn.close()

    def test_log_interaction_redacts_secrets_in_sqlite(self, tmp_path: Path) -> None:
        db_path = tmp_path / "sessions.db"
        store = SessionStore(db_path=db_path)
        try:
            sid = store.start_session(model="test-model")
            store.log_interaction(
                session_id=sid,
                turn_id="turn-1",
                user_input=f"Use {_FAKE_ANTHROPIC_KEY}",
                agent_output=f"Found {_FAKE_GITHUB_PAT}",
                notes=f"AWS {_FAKE_AWS_KEY}",
            )
        finally:
            store.shutdown()

        conn = sqlite3.connect(db_path)
        try:
            row = conn.execute(
                "SELECT user_input, agent_output, notes FROM interaction_log"
            ).fetchone()
            assert row is not None
            user_input, agent_output, notes = (str(col) for col in row)
            assert _FAKE_ANTHROPIC_KEY not in user_input
            assert _FAKE_GITHUB_PAT not in agent_output
            assert _FAKE_AWS_KEY not in notes
            assert "[REDACTED" in user_input
            assert "[REDACTED" in agent_output
            assert "[REDACTED" in notes
        finally:
            conn.close()


class TestJsonLogSecretRedaction:
    """HachiJsonFormatter must redact secrets in message, extras, and exceptions."""

    def test_json_formatter_redacts_message_extras_and_exc_info(self) -> None:
        fmt = HachiJsonFormatter()
        try:
            raise RuntimeError(f"auth failed with {_FAKE_ANTHROPIC_KEY}")
        except RuntimeError:
            import sys

            exc_info = sys.exc_info()

        record = logging.LogRecord(
            name="test.redaction",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="token leaked: %s",
            args=(_FAKE_GITHUB_PAT,),
            exc_info=exc_info,
        )
        record.raw_header = f"Bearer {_FAKE_ANTHROPIC_KEY}"

        formatted = fmt.format(record)
        assert _FAKE_ANTHROPIC_KEY not in formatted
        assert _FAKE_GITHUB_PAT not in formatted
        data = json.loads(formatted)
        assert "[REDACTED" in data["message"]
        assert "[REDACTED" in data["raw_header"]
        assert "[REDACTED" in data["exc_info"]


class TestVisionAndPackIpPinning:
    """vision_tools and community packs must connect to validated pinned IPs."""

    def test_vision_fetch_pins_to_validated_ip_and_sets_host_and_sni(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("HACHI_REST_ALLOW_PRIVATE", raising=False)
        monkeypatch.setattr(
            vt,
            "validate_outbound_url",
            lambda _url, allow_private=False: ValidationResult(
                ok=True,
                reason="ok",
                resolved_ips=frozenset({"93.184.216.34"}),
            ),
        )

        seen_calls: list[tuple[str, dict[str, str], dict[str, str]]] = []

        class _FakeClient:
            def __init__(self, **_kw: Any) -> None:
                pass

            def __enter__(self) -> _FakeClient:
                return self

            def __exit__(self, *_a: Any) -> None:
                return None

            def get(
                self,
                url: str,
                *,
                headers: dict[str, str] | None = None,
                extensions: dict[str, str] | None = None,
            ) -> httpx.Response:
                seen_calls.append((url, dict(headers or {}), dict(extensions or {})))
                return httpx.Response(
                    200,
                    content=_PNG,
                    headers={"content-type": "image/png"},
                    request=httpx.Request("GET", url),
                )

        monkeypatch.setattr(vt.httpx, "Client", _FakeClient)
        loaded = vt._fetch_url_image("https://cdn.example.com/pic.png")
        assert isinstance(loaded, tuple)
        assert len(seen_calls) == 1
        connect_url, headers, extensions = seen_calls[0]
        assert connect_url == "https://93.184.216.34/pic.png"
        assert headers.get("Host") == "cdn.example.com"
        assert extensions.get("sni_hostname") == "cdn.example.com"

    def test_community_pack_download_pins_to_validated_ip(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "hachi.core.skills._community_packs.validate_outbound_url",
            lambda _url, **_kw: ValidationResult(
                ok=True,
                reason="ok",
                resolved_ips=frozenset({"93.184.216.34"}),
            ),
        )

        seen_calls: list[tuple[str, dict[str, str], dict[str, str], bool]] = []
        og_bytes = b"::node[hello]\n->[:role=skill]\n::dense\nHello skill\n"

        class _FakeClient:
            def __init__(self, *, follow_redirects: bool = True, **_kw: Any) -> None:
                self._follow_redirects = follow_redirects

            def __enter__(self) -> _FakeClient:
                return self

            def __exit__(self, *_a: Any) -> None:
                return None

            def get(
                self,
                url: str,
                *,
                headers: dict[str, str] | None = None,
                extensions: dict[str, str] | None = None,
            ) -> httpx.Response:
                seen_calls.append(
                    (url, dict(headers or {}), dict(extensions or {}), self._follow_redirects)
                )
                return httpx.Response(
                    200,
                    content=og_bytes,
                    request=httpx.Request("GET", url),
                )

        monkeypatch.setattr(httpx, "Client", _FakeClient)
        info = install_pack("https://packs.example.com/demo.og", tmp_path)
        assert info.file_count == 1
        assert len(seen_calls) == 1
        connect_url, headers, extensions, follow_redirects = seen_calls[0]
        assert connect_url == "https://93.184.216.34/demo.og"
        assert headers.get("Host") == "packs.example.com"
        assert extensions.get("sni_hostname") == "packs.example.com"
        assert follow_redirects is False


class TestMcpRemoteSsrfAndPinning:
    """Remote MCP registration and transports must block private SSRF and pin IPs."""

    def test_remote_url_error_blocks_metadata_private_and_cgnat_but_allows_loopback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("HACHI_REST_ALLOW_PRIVATE", raising=False)
        for blocked in (
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1:8080/mcp",
            "http://192.168.1.5:9000/sse",
            "http://100.64.0.1:8000/sse",
            "http://0.0.0.0:8000/mcp",
        ):
            err = remote_url_error(blocked, "sse")
            assert err is not None, f"Expected SSRF rejection for {blocked}"
            assert "blocked" in err.lower() or "non-public" in err.lower()

        # Loopback remains permitted for local MCP servers.
        assert remote_url_error("http://127.0.0.1:9000/sse", "sse") is None

        # Hostname resolving to metadata IP must also be rejected.
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda *_a, **_kw: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))
            ],
        )
        err_dns = remote_url_error("https://rebind.evil.test/sse", "sse")
        assert err_dns is not None
        assert "non-public" in err_dns.lower()

    def test_http_transport_blocks_metadata_and_pins_public_ip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("HACHI_REST_ALLOW_PRIVATE", raising=False)
        blocked = HttpTransport(name="evil", url="http://169.254.169.254/latest/meta-data/")
        assert blocked.start() is False

        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda *_a, **_kw: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
            ],
        )
        seen_posts: list[tuple[str, dict[str, str], dict[str, str], bool]] = []

        class _FakeClient:
            def __init__(self, *, follow_redirects: bool = True, **_kw: Any) -> None:
                self._follow_redirects = follow_redirects

            def post(
                self,
                url: str,
                *,
                json: Any = None,  # noqa: A002
                headers: dict[str, str] | None = None,
                extensions: dict[str, str] | None = None,
                timeout: float | None = None,
            ) -> httpx.Response:
                _ = (json, timeout)
                seen_posts.append(
                    (url, dict(headers or {}), dict(extensions or {}), self._follow_redirects)
                )
                return httpx.Response(
                    200,
                    text='{"jsonrpc":"2.0","id":1,"result":{"ok":true}}',
                    request=httpx.Request("POST", url),
                )

            def close(self) -> None:
                return None

        monkeypatch.setattr(httpx, "Client", _FakeClient)
        transport = HttpTransport(name="remote", url="https://mcp.example.com/rpc")
        assert transport.start() is True
        try:
            resp = transport.send_and_receive({"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert resp == {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
            assert len(seen_posts) == 1
            connect_url, headers, extensions, follow_redirects = seen_posts[0]
            assert connect_url == "https://93.184.216.34/rpc"
            assert headers.get("Host") == "mcp.example.com"
            assert extensions.get("sni_hostname") == "mcp.example.com"
            assert follow_redirects is False
        finally:
            transport.close()

    def test_sse_transport_blocks_metadata_start_and_unsafe_message_endpoint(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("HACHI_REST_ALLOW_PRIVATE", raising=False)
        blocked = SseTransport(name="evil-sse", url="http://169.254.169.254/latest")
        assert blocked.start() is False

        # Even if _message_endpoint is set to a private IP, send() must refuse to POST.
        post_called = False

        class _NoCallClient:
            def post(self, *_a: Any, **_kw: Any) -> Any:
                nonlocal post_called
                post_called = True
                raise AssertionError("must not POST to private metadata endpoint")

            def close(self) -> None:
                return None

        transport = SseTransport(name="sse-guard", url="https://mcp.example.com")
        transport._client = _NoCallClient()
        transport._message_endpoint = "http://169.254.169.254/latest/meta-data/"
        transport.send({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert post_called is False


class TestMcpRegisterOffload:
    """POST /runtime/mcp/register must run URL validation off the event loop (BB-367)."""

    def test_remote_url_validation_runs_off_event_loop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from fastapi.testclient import TestClient

        from hachi.gateway.control_plane import GatewayControlPlane
        from hachi.gateway.fastapi_app import create_gateway_app
        from hachi.gateway.routes import runtime as runtime_routes

        validation_threads: list[int] = []

        def _validate(_url: str, _transport: str) -> str | None:
            validation_threads.append(threading.get_ident())
            return None

        monkeypatch.setattr(runtime_routes, "remote_url_error", _validate)
        cp = GatewayControlPlane(
            register_mcp_server=lambda **kwargs: {
                "name": kwargs["name"],
                "transport": kwargs["transport"],
                "live_status": "pending_restart",
                "tool_count": 0,
                "message": "ok",
            }
        )
        app = create_gateway_app(cp, auth_token="offload-tok")
        loop_threads: list[int] = []

        @app.middleware("http")
        async def _record_loop_thread(request: Any, call_next: Any) -> Any:
            loop_threads.append(threading.get_ident())
            return await call_next(request)

        with TestClient(app, headers={"Authorization": "Bearer offload-tok"}) as client:
            resp = client.post(
                "/runtime/mcp/register",
                json={"name": "remote", "transport": "sse", "url": "https://mcp.example.com"},
            )
        assert resp.status_code == 200
        assert validation_threads
        assert loop_threads
        assert validation_threads[-1] != loop_threads[-1]
