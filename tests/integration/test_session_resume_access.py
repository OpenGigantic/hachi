"""BB-1353: who can resume a session after a restart, and with which permissions."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

from hachi.gateway.control_plane import GatewayHTTPServer
from tests.integration.gateway_restarts import (
    OTHER_TOKEN,
    Gateway,
    World,
    first_run,
    pending,
    run_gateway,
    set_tier,
    sql,
    wait_for_request,
)

_UNKNOWN_ID = "7d3cbd3e-0000-4000-8000-000000000000"


def _answers(gateway: Gateway, session_id: str) -> dict[str, tuple[int, str]]:
    """Return what every session route answers for *session_id*, with the id blanked out."""
    base = f"/sessions/{session_id}"
    body = {"prompt": "let me in"}
    stream = {"poll_interval": 0, "max_idle_cycles": 1}
    responses = {
        "send": gateway.http.post(f"{base}/messages", json=body),
        "send again": gateway.http.post(
            f"{base}/messages", json=body, headers={"Idempotency-Key": "k"}
        ),
        "state": gateway.http.get(base),
        "events": gateway.http.get(f"{base}/events"),
        "messages": gateway.http.get(f"{base}/messages"),
        "stream": gateway.http.get(f"{base}/stream", params=stream),
        "spend": gateway.http.get("/spend", params={"session_id": session_id}),
        "interrupt": gateway.http.post(f"{base}/interrupt"),
        "close": gateway.http.delete(base),
    }
    return {
        name: (response.status_code, response.text.replace(session_id, "<id>"))
        for name, response in responses.items()
    }


@pytest.mark.parametrize("first_token", [OTHER_TOKEN, None], ids=["other-owner", "no-owner"])
def test_a_token_that_does_not_own_the_session_gets_the_answers_of_an_unknown_id(
    world: World, first_token: str | None
) -> None:
    ids = first_run(token=first_token)

    with run_gateway() as gateway:
        assert _answers(gateway, ids.gateway) == _answers(gateway, _UNKNOWN_ID)
        assert gateway.runtime.boots == []

    assert sql("SELECT closed_at FROM sessions") == [(None,)]


def test_another_token_cannot_tell_a_saved_id_from_an_unknown_one_by_sending(
    world: World,
) -> None:
    ids = first_run(token=OTHER_TOKEN)

    with run_gateway() as gateway:
        refused = gateway.post(ids.saved, "let me in")
        unknown = gateway.post(_UNKNOWN_ID, "let me in")
        assert gateway.runtime.boots == []

    assert refused.status_code == unknown.status_code == 400
    assert refused.text.replace(ids.saved, _UNKNOWN_ID) == unknown.text


def test_a_session_without_a_saved_owner_resumes_for_no_token(world: World) -> None:
    """Such a session stays readable, as it was, but nobody can speak in it."""
    ids = first_run(token=None)

    with run_gateway() as gateway:
        answers = [gateway.post(session_id, "let me in") for session_id in ids]
        assert gateway.runtime.boots == []

    assert [answer.json()["code"] for answer in answers] == ["unknown_session", "session_expired"]


def test_a_session_resumes_without_a_token_when_the_gateway_uses_none(world: World) -> None:
    ids = first_run(token=None)
    with run_gateway(token=None) as gateway:
        gateway.say(ids.gateway, "second")
    assert world.model.user_texts() == ["first", "second"]


def test_a_resumed_session_has_the_permission_tier_in_force_now(
    world: World, tmp_path: Path
) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    note = tmp_path / "outside.txt"
    note.write_text("from outside", encoding="utf-8")
    set_tier("unrestricted")
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        assert "from outside" in gateway.call_tool(session_id, "read_file", path=str(note))

    set_tier("sandbox", allowed)
    with run_gateway() as gateway:
        reply = gateway.call_tool(session_id, "read_file", path=str(note))

    assert "Permission Denied" in reply
    assert "from outside" not in reply


def test_approvals_and_grants_end_with_the_gateway_process(world: World, tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    note = tmp_path / "outside.txt"
    note.write_text("from outside", encoding="utf-8")
    set_tier("guided", allowed)

    with ThreadPoolExecutor() as clients:
        with run_gateway() as gateway:
            session_id = gateway.open_session()
            turn = clients.submit(gateway.call_tool, session_id, "read_file", path=str(note))
            granted = wait_for_request(gateway)
            decision = {"action": "approve"}
            assert gateway.http.post(f"/approvals/{granted}", json=decision).status_code == 200
            assert "from outside" in turn.result(timeout=20)
            assert "from outside" in gateway.call_tool(session_id, "read_file", path=str(note))
            unanswered = clients.submit(
                gateway.post, session_id, 'CALL {"name": "read_file", "input": {"path": "/etc/x"}}'
            )
            old_request = wait_for_request(gateway)
            gateway.runtime.shutdown()
            unanswered.exception(timeout=20)

        with run_gateway() as gateway:
            gateway.say(session_id, "hello again")
            assert pending(gateway) == []
            answer = gateway.http.post(f"/approvals/{old_request}", json=decision)
            assert answer.status_code == 404
            turn = clients.submit(gateway.call_tool, session_id, "read_file", path=str(note))
            asked_again = wait_for_request(gateway)
            gateway.http.post(f"/approvals/{asked_again}", json={"action": "deny"})
            assert "Permission Denied" in turn.result(timeout=20)


@pytest.mark.parametrize("closed_after_restart", [False, True])
def test_a_closed_session_stays_closed(world: World, closed_after_restart: bool) -> None:
    ids = first_run()
    with run_gateway() as gateway:
        if not closed_after_restart:
            gateway.say(ids.gateway, "second")
        assert gateway.http.delete(f"/sessions/{ids.gateway}").status_code == 200

    with run_gateway() as gateway:
        answers = [gateway.post(session_id, "still there?") for session_id in ids]
        assert gateway.http.delete(f"/sessions/{ids.gateway}").status_code == 400
        assert gateway.http.get(f"/sessions/{ids.saved}/messages").status_code == 200
        assert gateway.runtime.boots == []

    assert [answer.json()["code"] for answer in answers] == ["unknown_session", "session_expired"]


@pytest.mark.parametrize("resumed_first", [False, True])
def test_a_deleted_session_stays_deleted(world: World, resumed_first: bool) -> None:
    ids = first_run()
    with run_gateway() as gateway:
        if resumed_first:
            gateway.say(ids.gateway, "second")
        assert gateway.http.delete(f"/sessions/{ids.saved}").status_code == 200
        assert [gateway.post(sid, "still there?").status_code for sid in ids] == [400, 400]

    with run_gateway() as gateway:
        assert [gateway.post(sid, "still there?").status_code for sid in ids] == [400, 400]
        assert gateway.runtime.boots == []
    assert sql("SELECT id FROM sessions") == []


@pytest.mark.parametrize("which", ["gateway", "saved"])
def test_a_session_closed_while_it_resumes_does_not_come_back(world: World, which: str) -> None:
    ids = first_run()
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        gateway.runtime.hold_boot = threading.Event()
        turn = clients.submit(gateway.post, ids.gateway, "second")
        assert gateway.runtime.boot_started.wait(timeout=20)
        closed = gateway.http.delete(f"/sessions/{getattr(ids, which)}")
        gateway.runtime.hold_boot.set()

        assert closed.status_code == 200
        assert turn.result(timeout=20).json()["code"] == "unknown_session"
        assert gateway.runtime._agents == {}
        assert gateway.post(ids.gateway, "third").json()["code"] == "unknown_session"


def test_a_stream_of_another_token_stays_empty_when_the_owner_resumes(
    world: World, tmp_path: Path
) -> None:
    """It was let in while the id named nothing, so it has to be checked again."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    set_tier("guided", allowed)
    ids = first_run()
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        intruder = GatewayHTTPServer(gateway.plane, auth_token=OTHER_TOKEN)
        url = f"http://127.0.0.1:{intruder.start()}/sessions/{ids.gateway}/stream"
        headers = {"Authorization": f"Bearer {OTHER_TOKEN}"}
        params = {"poll_interval": 0.05, "max_idle_cycles": 600}
        try:
            with httpx.stream("GET", url, params=params, headers=headers, timeout=60) as stream:
                lines = stream.iter_lines()
                assert next(lines) == ": connected"
                turn = clients.submit(gateway.call_tool, ids.gateway, "read_file", path="/etc/x")
                request = wait_for_request(gateway)
                first = next(line for line in lines if line and not line.startswith(":"))
            assert first == "event: closed"
            assert not turn.done()  # Leaving the stream did not interrupt the owner's turn.
            gateway.http.post(f"/approvals/{request}", json={"action": "deny"})
            assert "Permission Denied" in turn.result(timeout=20)
        finally:
            intruder.stop()
