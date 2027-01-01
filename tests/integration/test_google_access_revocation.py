"""Ending Hachi's access to a Google account, by command and in the web UI."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

import httpx
import keyring
import pytest
from fastapi.testclient import TestClient
from keyring.errors import KeyringLocked
from typer.testing import CliRunner, Result

from hachi.cli.main import app
from hachi.core.security import create_default_secret_store
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app
from hachi.integrations.oauth import OAuthManager
from hachi.integrations.oauth_flow import OAuthTokenStore, oauth_disconnect

GOOGLE = "https://oauth2.googleapis.com"
PERMISSIONS_PAGE = "https://myaccount.google.com/permissions"
AGENT_TOKEN = {"access_token": "made-up-access-1", "refresh_token": "made-up-refresh-1"}
WEB_TOKEN = {"access_token": "made-up-access-2", "refresh_token": "made-up-refresh-2"}
BOTH_OUTPUTS = pytest.mark.parametrize("options", [[], ["--json"]], ids=["text", "json"])


class GoogleStandIn:
    """A server on this computer that ends the access of the tokens it knows.

    Attributes:
        valid: The tokens that it accepts, which are the refresh tokens at first: the access
            tokens have expired.
        is_one_access: Whether all tokens belong to one access, which ends as a whole.
        ended: The tokens whose access was ended, in order.
        paths: The path of each request, with its query.
    """

    def __init__(self) -> None:
        self.valid = {AGENT_TOKEN["refresh_token"], WEB_TOKEN["refresh_token"]}
        self.is_one_access = False
        self.ended: list[str] = []
        self.paths: list[str] = []
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                sent = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                self._answer(*stand_in.revoke(self.path, sent))

            def _answer(self, status: int, body: dict[str, str]) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *_args: object) -> None:
                """Keep the output of the tests clean."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever)
        self._thread.start()
        self.address = f"http://127.0.0.1:{self._server.server_address[1]}"

    def revoke(self, path: str, sent: str) -> tuple[int, dict[str, str]]:
        """Return the status and the body for a request."""
        self.paths.append(path)
        query = path.partition("?")[2]
        [token] = (parse_qs(sent) or parse_qs(query))["token"]
        if token not in self.valid:
            return 400, {"error": "invalid_token", "error_description": "Token expired or revoked"}
        self.valid -= self.valid if self.is_one_access else {token}
        self.ended.append(token)
        return 200, {}

    def close(self) -> None:
        """Stop answering, so that the next request finds no server."""
        if self._thread.is_alive():
            self._server.shutdown()
            self._thread.join()
            self._server.server_close()


@pytest.fixture
def google(isolated_hachi_home: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[GoogleStandIn]:
    """A stand-in that gets every request meant for Google's OAuth server."""
    for name in ("GOOGLE_CLIENT_ID", "HACHI_OAUTH_GOOGLE_CLIENT_ID"):
        monkeypatch.delenv(name, raising=False)
    stand_in = GoogleStandIn()
    post = httpx.post

    def post_to_stand_in(url: str, **options: Any) -> httpx.Response:
        return post(url.replace(GOOGLE, stand_in.address), **options)

    monkeypatch.setattr(httpx, "post", post_to_stand_in)
    yield stand_in
    stand_in.close()


def save(*, agent: dict[str, str] | None = None, web: dict[str, str] | None = None) -> None:
    """Save a sign-in of ``hachi google-auth``, one of the web UI, or both."""
    if agent is not None:
        OAuthManager(create_default_secret_store()).save_token("google", agent)
    if web is not None:
        OAuthTokenStore(create_default_secret_store()).save("google", web)


def find_token() -> dict[str, Any] | None:
    """Return the sign-in that Hachi's Google tools would use."""
    return OAuthManager(create_default_secret_store()).get_token("google")


def revoke(*options: str) -> Result:
    return CliRunner().invoke(app, ["google-auth", "--revoke", *options])


def shown(result: Result) -> str:
    return " ".join(result.output.split())


def read_flags(result: Result) -> dict[str, bool]:
    """Return the flags of the JSON object, which has to be all of stdout."""
    answer = json.loads(result.stdout)
    assert isinstance(answer.pop("detail" if answer["ok"] else "error"), str)
    return answer


@BOTH_OUTPUTS
def test_revoke_ends_the_access_at_google(google: GoogleStandIn, options: list[str]) -> None:
    """BB-1085: the command only deleted the token here, and needed a client ID for that."""
    save(agent=AGENT_TOKEN)

    result = revoke(*options)

    assert result.exit_code == 0, result.output
    assert google.ended == [AGENT_TOKEN["refresh_token"]]
    assert find_token() is None
    if options:
        assert read_flags(result) == {"ok": True, "revoked": True, "deleted": True}
    assert "Google ended Hachi's access" in shown(result)


def test_without_a_refresh_token_the_access_token_is_sent(google: GoogleStandIn) -> None:
    google.valid = {"made-up-access-1"}
    save(agent={"access_token": "made-up-access-1"})

    assert revoke().exit_code == 0
    assert google.ended == ["made-up-access-1"]


@BOTH_OUTPUTS
@pytest.mark.parametrize("problem", ["refused", "not reachable"])
def test_an_unconfirmed_end_is_called_that(
    google: GoogleStandIn, options: list[str], problem: str
) -> None:
    """BB-1085: the command said "revoked" whatever happened at Google."""
    save(agent=AGENT_TOKEN)
    google.valid = set()
    if problem == "not reachable":
        google.close()

    result = revoke(*options)

    assert result.exit_code == 1
    assert find_token() is None
    assert PERMISSIONS_PAGE in shown(result)
    if options:
        assert read_flags(result) == {"ok": False, "revoked": False, "deleted": True}
    assert "only from this computer" in shown(result)


@BOTH_OUTPUTS
def test_without_a_sign_in_there_is_nothing_to_revoke(
    google: GoogleStandIn, options: list[str]
) -> None:
    result = revoke(*options)

    assert result.exit_code == 0, result.output
    assert google.paths == []
    assert "nothing to revoke" in shown(result)
    if options:
        assert read_flags(result) == {"ok": True, "revoked": False, "deleted": False}


@BOTH_OUTPUTS
def test_a_closed_keychain_isnt_an_empty_one(
    google: GoogleStandIn, monkeypatch: pytest.MonkeyPatch, options: list[str]
) -> None:
    """BB-1085: a sign-in that can't be read must not be reported as missing."""
    save(agent=AGENT_TOKEN)

    def refuse(*_args: object) -> None:
        raise KeyringLocked("locked")

    for operation in ("get_password", "set_password", "delete_password"):
        monkeypatch.setattr(keyring, operation, refuse)

    result = revoke(*options)

    assert result.exit_code == 1
    assert "nothing to revoke" not in shown(result)
    assert "keychain" in shown(result)
    if options:
        assert read_flags(result) == {"ok": False, "revoked": False, "deleted": False}


@BOTH_OUTPUTS
def test_a_token_that_stays_here_is_named(
    google: GoogleStandIn, monkeypatch: pytest.MonkeyPatch, options: list[str]
) -> None:
    """The keychain gives the token away, and refuses to delete it."""
    save(agent=AGENT_TOKEN)
    monkeypatch.setattr(keyring, "delete_password", lambda *_args: None)

    result = revoke(*options)

    assert result.exit_code == 1
    assert google.ended == [AGENT_TOKEN["refresh_token"]]
    assert "The keychain still holds it" in shown(result)
    if options:
        assert read_flags(result) == {"ok": False, "revoked": True, "deleted": False}


def test_revoke_ends_a_sign_in_of_the_web_ui_too(google: GoogleStandIn) -> None:
    """BB-1086: the command left the token that the web UI had saved."""
    save(agent=AGENT_TOKEN, web=WEB_TOKEN)

    result = revoke()

    assert result.exit_code == 0, result.output
    assert sorted(google.ended) == [AGENT_TOKEN["refresh_token"], WEB_TOKEN["refresh_token"]]
    assert find_token() is None


def test_one_sign_in_in_both_places_is_revoked_once(google: GoogleStandIn) -> None:
    """Google refuses a token that it has just revoked, which would look like a failure."""
    save(agent={**WEB_TOKEN, "access_token": "made-up-access-3"}, web=WEB_TOKEN)

    result = revoke()

    assert result.exit_code == 0, result.output
    assert google.ended == [WEB_TOKEN["refresh_token"]]


@pytest.mark.parametrize("is_one_access", [False, True], ids=["two accounts", "one account"])
def test_one_confirmed_sign_in_of_two_isnt_enough(
    google: GoogleStandIn, is_one_access: bool
) -> None:
    """Google's answer is the same for both, so the message claims neither."""
    save(agent=AGENT_TOKEN, web=WEB_TOKEN)
    google.is_one_access = is_one_access
    if not is_one_access:
        google.valid.remove(AGENT_TOKEN["refresh_token"])

    result = revoke("--json")

    assert result.exit_code == 1
    assert read_flags(result) == {"ok": False, "revoked": False, "deleted": True}
    assert len(google.ended) == 1
    assert "one of the two saved sign-ins" in shown(result)
    assert "only from this computer" not in shown(result)
    assert PERMISSIONS_PAGE in shown(result)


def test_a_sign_in_after_an_older_revoke_is_found(google: GoogleStandIn) -> None:
    """BB-1086: the empty entry of an older version hid what the web UI saved later."""
    save(agent={}, web=WEB_TOKEN)

    assert find_token() == WEB_TOKEN


def test_the_empty_entry_of_an_older_revoke_is_no_sign_in(google: GoogleStandIn) -> None:
    save(agent={})

    assert "nothing to revoke" in shown(revoke())
    assert google.paths == []


def test_disconnecting_in_the_web_ui_ends_the_access_of_the_tools(google: GoogleStandIn) -> None:
    """BB-1086: the tools kept the token that ``hachi google-auth`` had saved."""
    save(agent=AGENT_TOKEN, web=WEB_TOKEN)
    client = TestClient(create_gateway_app(GatewayControlPlane()))

    response = client.post("/integrations/google/disconnect")

    assert response.status_code == 200, response.text
    assert response.json()["connected"] is False
    assert sorted(google.ended) == [AGENT_TOKEN["refresh_token"], WEB_TOKEN["refresh_token"]]
    assert find_token() is None


def test_disconnecting_without_a_confirmation_is_logged(
    google: GoogleStandIn, caplog: pytest.LogCaptureFixture
) -> None:
    save(web=WEB_TOKEN)
    google.valid = set()

    assert oauth_disconnect("google") == {"connected": False, "connector_id": "google"}
    assert "may not have ended at the provider: connector=google" in caplog.text
    assert find_token() is None


@pytest.mark.parametrize("problem", ["none", "refused", "not reachable"])
def test_no_token_is_logged_or_shown(
    google: GoogleStandIn, caplog: pytest.LogCaptureFixture, problem: str
) -> None:
    """BB-1085: the token was in the address of the request, which httpx logs."""
    caplog.set_level(logging.DEBUG)
    save(agent=AGENT_TOKEN, web=WEB_TOKEN)
    if problem != "none":
        google.valid = set()
    if problem == "not reachable":
        google.close()

    shown_or_logged = revoke().output
    save(agent=AGENT_TOKEN, web=WEB_TOKEN)
    oauth_disconnect("google")

    shown_or_logged += caplog.text
    assert "made-up-" not in shown_or_logged
    assert all(path == "/revoke" for path in google.paths)
    assert problem == "not reachable" or google.paths
