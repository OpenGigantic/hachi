"""What a person learns when the disk has no room left (BB-707)."""

from __future__ import annotations

import errno
import os
import sqlite3
from collections.abc import Iterator

import httpx
import pytest

from hachi.core.config import get_hachi_paths
from tests.integration.gateway_restarts import Gateway, World, run_gateway

_GUIDED = {"permissions": {"tier": "guided"}}


@pytest.fixture
def gateway(world: World) -> Iterator[Gateway]:
    with run_gateway() as running:
        yield running


def _refuse_to_save() -> None:
    with sqlite3.connect(get_hachi_paths().sessions_db) as database:
        database.execute(
            "CREATE TRIGGER full BEFORE INSERT ON messages"
            " BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END"
        )


def _save_a_setting_that_fails(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, error: OSError
) -> httpx.Response:
    def fail(*_: object, **__: object) -> None:
        raise error

    with monkeypatch.context() as disk:
        disk.setattr(os, "replace", fail)
        return gateway.http.put("/config/permissions", json=_GUIDED)


def test_an_answer_that_was_not_saved_says_so(gateway: Gateway) -> None:
    session = gateway.open_session()
    gateway.say(session, "first")
    _refuse_to_save()

    answer = gateway.post(session, "second").json()

    assert answer["outcome"] == "finished"
    assert answer["response"].startswith("RESULT second\n\n[Hachi couldn't save this message")
    assert "disk is full" in answer["response"]
    streamed = "".join(str(event["payload"].get("text", "")) for event in gateway.events(session))
    assert answer["response"] in streamed


def test_the_model_does_not_read_that_note(world: World, gateway: Gateway) -> None:
    session = gateway.open_session()
    _refuse_to_save()
    gateway.say(session, "first")

    gateway.say(session, "second")

    assert world.model.reply_texts() == ["RESULT first"]


@pytest.mark.parametrize("cause", [errno.ENOSPC, errno.EROFS, errno.EACCES])
def test_a_setting_that_was_not_saved_names_the_cause(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, cause: int
) -> None:
    error = OSError(cause, os.strerror(cause), "/home/clara/hachi/settings.toml")

    refused = _save_a_setting_that_fails(gateway, monkeypatch, error)

    assert refused.status_code == 507
    assert refused.json()["code"] == "storage_unusable"
    assert os.strerror(cause) in refused.json()["message"]
    assert "clara" not in refused.text


def test_another_failure_stays_an_unexpected_error(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = _save_a_setting_that_fails(gateway, monkeypatch, OSError(errno.EBADF, "odd"))

    assert refused.status_code == 500
    assert refused.json()["code"] == "internal_error"
