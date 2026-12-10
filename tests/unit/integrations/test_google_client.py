"""The Google HTTP client retries throttled calls and turns API errors into readable messages."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from hachi.integrations.google.client import GoogleHTTPClient

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


class _FakeOAuth:
    """Hands out a fixed token instead of running the Google consent flow."""

    def get_google_credentials(self, scopes: list[str]) -> str:
        return "tok-123"


def _client(
    monkeypatch: pytest.MonkeyPatch,
    answer: Callable[[httpx.Request], httpx.Response],
) -> tuple[GoogleHTTPClient, list[httpx.Request], list[float]]:
    sent: list[httpx.Request] = []
    slept: list[float] = []

    def record(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answer(request)

    real_client = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        return real_client(transport=httpx.MockTransport(record), **kwargs)

    monkeypatch.setattr("hachi.integrations.google.client.OAuthManager", _FakeOAuth)
    monkeypatch.setattr("hachi.integrations.google.client.httpx.Client", client)
    monkeypatch.setattr("hachi.integrations.google.client.time.sleep", slept.append)
    return GoogleHTTPClient(scopes=["scope-a"]), sent, slept


def _replies(*responses: httpx.Response) -> Callable[[httpx.Request], httpx.Response]:
    queue = list(responses)

    def answer(request: httpx.Request) -> httpx.Response:
        return queue.pop(0)

    return answer


def test_get_sends_the_token_and_params(monkeypatch: pytest.MonkeyPatch) -> None:
    google, sent, _ = _client(monkeypatch, _replies(httpx.Response(200, json={"items": [1]})))

    assert google.get("/drive/v3/files", params={"q": "name"}) == {"items": [1]}

    [request] = sent
    assert request.method == "GET"
    assert str(request.url) == "https://www.googleapis.com/drive/v3/files?q=name"
    assert request.headers["Authorization"] == "Bearer tok-123"


def test_a_throttled_call_waits_for_retry_after_and_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google, sent, slept = _client(
        monkeypatch,
        _replies(
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(503),
            httpx.Response(200, json={"ok": True}),
        ),
    )

    assert google.get("/x") == {"ok": True}
    assert len(sent) == 3
    assert slept == [2, 5]


def test_the_wait_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    google, _, slept = _client(
        monkeypatch,
        _replies(httpx.Response(429, headers={"Retry-After": "600"}), httpx.Response(200, json={})),
    )

    google.get("/x")

    assert slept == [30]


def test_exhausted_retries_raise_the_last_error(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"error": {"message": "Rate limit exceeded"}}
    google, sent, _ = _client(monkeypatch, lambda _: httpx.Response(503, json=body))

    with pytest.raises(RuntimeError) as info:
        google.get("/x")

    assert str(info.value) == "Google API error 503 for /x: Rate limit exceeded"
    assert len(sent) == 4


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (
            httpx.Response(400, json={"error": {"message": "Missing time zone"}}),
            "Google API error 400 for /x: Missing time zone",
        ),
        (
            httpx.Response(400, json={"error": "bad_request"}),
            "Google API error 400 for /x: bad_request",
        ),
        (
            httpx.Response(500, text="  upstream exploded  "),
            "Google API error 500 for /x: upstream exploded",
        ),
        (
            httpx.Response(500, json=["not", "an", "object"]),
            'Google API error 500 for /x: ["not","an","object"]',
        ),
        (httpx.Response(500, json={}), "Google API error 500 for /x"),
        (httpx.Response(404, text=""), "Google API error 404 for /x"),
    ],
)
def test_an_error_names_the_status_and_google_s_reason(
    monkeypatch: pytest.MonkeyPatch, response: httpx.Response, message: str
) -> None:
    google, _, _ = _client(monkeypatch, _replies(response))

    with pytest.raises(RuntimeError) as info:
        google.get("/x")

    assert str(info.value) == message


def test_a_deeply_nested_error_body_still_reports_the_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deep = "[" * 100_000 + "]" * 100_000
    google, _, _ = _client(monkeypatch, _replies(httpx.Response(500, text=deep)))

    with pytest.raises(RuntimeError) as info:
        google.get("/x")

    assert str(info.value).startswith("Google API error 500 for /x: [[[")


def test_a_disabled_api_gets_a_hint_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"error": {"message": "People API has not been used in project 42"}}
    google, _, _ = _client(monkeypatch, _replies(httpx.Response(403, json=body)))

    with pytest.raises(PermissionError) as info:
        google.get("https://people.googleapis.com/v1/people/me")

    message = str(info.value)
    assert message.startswith(
        "Google API returned 403 Forbidden for https://people.googleapis.com/v1/people/me: "
        "People API has not been used in project 42"
    )
    assert "the People API is not enabled for your Google Cloud project" in message


def test_another_403_points_at_scopes(monkeypatch: pytest.MonkeyPatch) -> None:
    google, _, _ = _client(monkeypatch, _replies(httpx.Response(403, text="nope")))

    with pytest.raises(PermissionError) as info:
        google.get("/drive/v3/files")

    message = str(info.value)
    assert message.startswith("Google API returned 403 Forbidden for /drive/v3/files: nope")
    assert "and that your OAuth scopes are correct." in message


def test_post_and_patch_send_json_and_read_empty_replies_as_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    google, sent, _ = _client(
        monkeypatch, _replies(httpx.Response(204), httpx.Response(200, json={"id": "e1"}))
    )

    assert google.post("/a", json_data={"k": "v"}, params={"p": "1"}) == {}
    assert google.patch("/b", json_data={"n": 2}) == {"id": "e1"}

    first, second = sent
    assert (first.method, str(first.url)) == ("POST", "https://www.googleapis.com/a?p=1")
    assert json.loads(first.content) == {"k": "v"}
    assert second.method == "PATCH"
    assert json.loads(second.content) == {"n": 2}


def test_delete_sends_params(monkeypatch: pytest.MonkeyPatch) -> None:
    google, sent, _ = _client(monkeypatch, _replies(httpx.Response(204)))

    assert google.delete("/c", params={"sendUpdates": "all"}) is None

    [request] = sent
    assert (request.method, str(request.url)) == (
        "DELETE",
        "https://www.googleapis.com/c?sendUpdates=all",
    )


def test_upload_sends_the_metadata_and_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    file = tmp_path / "notes.txt"
    file.write_bytes(b"hello drive")
    google, sent, _ = _client(monkeypatch, _replies(httpx.Response(200, json={"id": "f1"})))

    result = google.upload_multipart(
        "/upload/drive/v3/files", {"name": "notes.txt"}, str(file), "text/plain"
    )

    assert result == {"id": "f1"}
    [request] = sent
    assert request.headers["Authorization"] == "Bearer tok-123"
    assert request.headers["Content-Type"].startswith("multipart/form-data; boundary=")
    assert b'{"name": "notes.txt"}' in request.content
    assert b"hello drive" in request.content


def test_upload_of_a_missing_file_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    google, sent, _ = _client(monkeypatch, _replies())

    with pytest.raises(FileNotFoundError):
        google.upload_multipart("/u", {}, str(tmp_path / "absent.bin"), "text/plain")

    assert sent == []


@pytest.mark.parametrize("message", [None, ["quota", "exceeded"], 7])
def test_a_403_whose_message_is_not_text_still_raises_permission_error(
    monkeypatch: pytest.MonkeyPatch, message: object
) -> None:
    """BB-191: a 403 with a null or non-string message crashed with TypeError."""
    body = {"error": {"message": message}}
    google, _, _ = _client(monkeypatch, _replies(httpx.Response(403, json=body)))

    with pytest.raises(PermissionError) as info:
        google.get("/drive/v3/files")

    assert "and that your OAuth scopes are correct." in str(info.value)
