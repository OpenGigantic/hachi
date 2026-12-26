"""Tests for `hachi google-auth`.

All OAuth and hub calls are mocked: no browser windows or API calls.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
from typer.testing import CliRunner, Result

from hachi.cli.main import app

runner = CliRunner()

_FAKE_HUB_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar",
]


def _fake_hub() -> MagicMock:
    hub = MagicMock()
    svc1 = MagicMock()
    svc1.required_scopes = _FAKE_HUB_SCOPES[:1]
    svc2 = MagicMock()
    svc2.required_scopes = _FAKE_HUB_SCOPES[1:]
    hub._services = [svc1, svc2]
    return hub


def _fake_oauth(token: str = "tok_test") -> MagicMock:
    oauth = MagicMock()
    oauth.get_google_credentials.return_value = token
    return oauth


def _patches(*, oauth=None, hub=None):
    if oauth is None:
        oauth = _fake_oauth()
    if hub is None:
        hub = _fake_hub()
    return (
        patch("hachi.integrations.oauth.OAuthManager", return_value=oauth),
        patch("hachi.integrations.google.GoogleIntegrationHub", return_value=hub),
        patch("hachi.cli.commands.providers.create_default_secret_store", return_value=MagicMock()),
    )


class TestGoogleAuthNoCredentials:
    def test_exits_1_without_client_id(self, monkeypatch) -> None:
        monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
        result = runner.invoke(app, ["google-auth"])
        assert result.exit_code == 1

    def test_explains_missing_client_id(self, monkeypatch) -> None:
        monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
        result = runner.invoke(app, ["google-auth"])
        assert "GOOGLE_CLIENT_ID" in result.output

    def test_json_error_without_client_id(self, monkeypatch) -> None:
        monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
        result = runner.invoke(app, ["google-auth", "--json"])
        assert result.exit_code == 1
        data = json.loads(result.output)
        assert data["ok"] is False
        assert "GOOGLE_CLIENT_ID" in data["error"]


class TestGoogleAuthSuccess:
    def test_exits_0_on_success(self, monkeypatch) -> None:
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client")
        p1, p2, p3 = _patches()
        with p1, p2, p3:
            result = runner.invoke(app, ["google-auth"])
        assert result.exit_code == 0

    def test_shows_success_message(self, monkeypatch) -> None:
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client")
        p1, p2, p3 = _patches()
        with p1, p2, p3:
            result = runner.invoke(app, ["google-auth"])
        assert "authenticated" in result.output.lower() or "✓" in result.output

    def test_json_ok_true_on_success(self, monkeypatch) -> None:
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client")
        p1, p2, p3 = _patches()
        with p1, p2, p3:
            result = runner.invoke(app, ["google-auth", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["ok"] is True
        assert "scopes_requested" in data
        assert data["scopes_requested"] == 2

    def test_collects_scopes_from_hub_services(self, monkeypatch) -> None:
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client")
        oauth = _fake_oauth()
        p1, p2, p3 = _patches(oauth=oauth)
        with p1, p2, p3:
            runner.invoke(app, ["google-auth"])
        # Verify get_google_credentials was called with the aggregated scopes.
        call_args = oauth.get_google_credentials.call_args
        assert call_args is not None
        scopes_passed = call_args[0][0]  # first positional arg
        assert len(scopes_passed) == 2
        assert all(s in scopes_passed for s in _FAKE_HUB_SCOPES)


class TestGoogleAuthRevoke:
    """The command with a Google that confirms. The other cases are in the integration tests."""

    @staticmethod
    def _revoke(monkeypatch, *options: str) -> tuple[Result, _MemorySecretStore]:
        from hachi.integrations.oauth import OAuthManager

        store = _MemorySecretStore()
        OAuthManager(secret_store=store).save_token("google", {"access_token": "made-up"})
        monkeypatch.setattr(httpx, "post", lambda *_a, **_k: httpx.Response(200))
        with patch("hachi.cli.commands.providers.create_default_secret_store", return_value=store):
            return runner.invoke(app, ["google-auth", "--revoke", *options]), store

    def test_revoke_clears_token(self, monkeypatch) -> None:
        result, store = self._revoke(monkeypatch)
        assert result.exit_code == 0
        assert store.items == {}

    def test_revoke_json_output(self, monkeypatch) -> None:
        result, _ = self._revoke(monkeypatch, "--json")
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["ok"] is True
        assert data["revoked"] is True

    def test_revoke_shows_confirmation(self, monkeypatch) -> None:
        result, _ = self._revoke(monkeypatch)
        assert "Google ended Hachi's access" in result.output


class TestGoogleAuthFailure:
    def test_auth_exception_exits_1(self, monkeypatch) -> None:
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client")
        oauth = _fake_oauth()
        oauth.get_google_credentials.side_effect = RuntimeError("OAuth denied")
        p1, p2, p3 = _patches(oauth=oauth)
        with p1, p2, p3:
            result = runner.invoke(app, ["google-auth"])
        assert result.exit_code == 1

    def test_auth_exception_json_has_error(self, monkeypatch) -> None:
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client")
        oauth = _fake_oauth()
        oauth.get_google_credentials.side_effect = RuntimeError("OAuth denied")
        p1, p2, p3 = _patches(oauth=oauth)
        with p1, p2, p3:
            result = runner.invoke(app, ["google-auth", "--json"])
        assert result.exit_code == 1
        data = json.loads(result.output)
        assert data["ok"] is False
        assert "OAuth denied" in data["error"]


class _MemorySecretStore:
    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.items.get(name)

    def set(self, name: str, value: str, metadata: object = None) -> None:
        self.items[name] = value

    def delete(self, name: str) -> None:
        self.items.pop(name, None)

    def list_metadata(self) -> list[Any]:
        return []

    def healthcheck(self) -> dict[str, str]:
        return {"status": "ok"}


class _TokenResponse:
    is_success = True
    status_code = 200

    def json(self) -> dict[str, object]:
        return {"access_token": "fresh", "expires_in": 3600}


class TestGoogleAuthJsonStdout:
    def test_json_stdout_is_only_the_result_when_the_token_refreshes(self, monkeypatch) -> None:
        """BB-189: the OAuth manager's progress lines went to stdout ahead of the JSON."""
        from hachi.integrations.oauth import OAuthManager

        monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client")
        store = _MemorySecretStore()
        OAuthManager(secret_store=store).save_token(
            "google",
            {
                "access_token": "stale",
                "refresh_token": "r1",
                "scope": " ".join(_FAKE_HUB_SCOPES),
                "expires_at": 0,
            },
        )
        monkeypatch.setattr(
            "hachi.integrations.oauth.httpx.post", lambda *_a, **_k: _TokenResponse()
        )
        with (
            patch("hachi.integrations.google.GoogleIntegrationHub", return_value=_fake_hub()),
            patch("hachi.cli.commands.providers.create_default_secret_store", return_value=store),
        ):
            result = runner.invoke(app, ["google-auth", "--json"])

        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout) == {"ok": True, "scopes_requested": 2}
