"""BB-772: a chat changes a part of a file, and leaves the rest of it as it is."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from tests.integration.gateway_restarts import (
    Gateway,
    pending,
    run_gateway,
    set_tier,
    wait_for_request,
)
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

_LINES = "[server]\nport = 8080\n\n\n[log]\n"
_NEW_PORT = {"old_text": "port = 8080", "new_text": "port = 9090"}


def _call(gateway: Gateway, server: ModelServer, chat: str, name: str, **tool_input: str) -> None:
    server.calls = [{"name": name, "input": tool_input}]
    gateway.say(chat, "Go on.")
    assert server.calls == []


def test_a_chat_edits_a_file_without_asking_and_can_undo_it(
    chosen: ModelServer, tmp_path: Path
) -> None:
    configure(chosen, "openai-compatible", "mine")
    set_tier("guided", tmp_path)
    file = tmp_path / "app.ini"
    file.write_text(_LINES, encoding="utf-8")

    with run_gateway() as gateway:
        chat = gateway.open_session()
        _call(gateway, chosen, chat, "edit_file", path=str(file), **_NEW_PORT)
        assert file.read_text(encoding="utf-8") == _LINES.replace("8080", "9090")
        assert pending(gateway) == []

        undo = threading.Thread(
            target=_call,
            args=(gateway, chosen, chat, "rollback_changes"),
            kwargs={"path": str(file)},
        )
        undo.start()  # It asks, because an undo can also remove a file.
        answer = {"action": "allow_once", "rationale": ""}
        gateway.http.post(f"/approvals/{wait_for_request(gateway)}", json=answer).raise_for_status()
        undo.join()

    assert file.read_text(encoding="utf-8") == _LINES


def test_a_chat_can_not_edit_a_file_in_the_read_only_tier(
    chosen: ModelServer, tmp_path: Path
) -> None:
    configure(chosen, "openai-compatible", "mine")
    set_tier("sandbox", tmp_path)
    file = tmp_path / "app.ini"
    file.write_text(_LINES, encoding="utf-8")

    with run_gateway() as gateway:
        chat = gateway.open_session()
        _call(gateway, chosen, chat, "edit_file", path=str(file), **_NEW_PORT)

    assert file.read_text(encoding="utf-8") == _LINES
