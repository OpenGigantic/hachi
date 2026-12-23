"""What Hachi reads from the part of an answer that arrived before the call ended."""

from __future__ import annotations

import gzip

import httpcore
import httpx
import pytest

from hachi.core.llm import LoggedRequest, TokenUsage, UnfinishedCall, unfinished_calls

TEXT = b'data: {"choices": [{"delta": {"content": "Half a"}}]}\n\n'


def _answered(body: bytes, **headers: str) -> LoggedRequest:
    request = LoggedRequest("m")
    request.is_answered = True
    request.headers = httpx.Headers(headers)
    request.body += body
    return request


@pytest.mark.parametrize(
    ("body", "written"),
    [
        pytest.param(b"", "", id="only the headers"),
        pytest.param(b": PROCESSING\n\n: PROCESSING\n\n", "", id="only signs of life"),
        pytest.param(TEXT + TEXT[:30], "Half a", id="an event that broke off"),
        pytest.param(
            TEXT + b"data: null\n\ndata: [1]\n\n", "Half a", id="events without a meaning"
        ),
    ],
)
def test_an_answer_that_had_begun_is_billed(body: bytes, written: str) -> None:
    assert unfinished_calls([_answered(body)]) == [UnfinishedCall("m", written)]


def test_a_compressed_answer_is_read() -> None:
    packed = gzip.compress(TEXT * 50)[:-8]  # The end is missing, as after a broken connection.

    [call] = unfinished_calls([_answered(packed, **{"content-encoding": "gzip"})])

    assert call.written.startswith("Half a")


@pytest.mark.parametrize("body", [b"upstream is busy", b'data: {"error": {"message": "busy"}}\n\n'])
def test_an_error_with_a_status_of_200_is_not_billed(body: bytes) -> None:
    assert unfinished_calls([_answered(body)]) == []


def test_the_last_counts_of_the_server_are_kept() -> None:
    counts = b'data: {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": %d}}\n\n'

    [call] = unfinished_calls([_answered(TEXT + counts % 1 + counts % 2)])

    assert call.usage == TokenUsage(input_tokens=9, output_tokens=2)


@pytest.mark.parametrize(("method", "is_billed"), [("POST", True), ("CONNECT", False)])
def test_a_stopped_request_is_billed_once_the_server_has_it(method: str, is_billed: bool) -> None:
    """BB-556: a proxy answers the CONNECT before the model's server gets anything."""
    request = LoggedRequest("m")
    request.was_stopped = True

    sent = httpcore.Request(method, "https://model.example/v1/messages")
    request.follow("http11.receive_response_headers.started", {"request": sent})

    assert request.is_billed is is_billed
