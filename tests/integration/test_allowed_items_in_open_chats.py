"""A folder or command that a person allows or removes in the settings counts in open chats."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.integration.gateway_restarts import Gateway, pending, run_gateway, set_tier
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")


def _runs_without_asking(
    gateway: Gateway, server: ModelServer, session_id: str, call: dict[str, object]
) -> bool:
    """Let the model make *call* in the chat, refuse it if Hachi asks, and return if it ran."""
    server.calls = [call]
    turn = threading.Thread(target=gateway.post, args=(session_id, "Go on."))
    asked = False
    turn.start()
    while turn.is_alive():
        for request in pending(gateway):
            asked = True
            answer = {"action": "deny", "rationale": ""}
            gateway.http.post(f"/approvals/{request['request_id']}", json=answer)
        turn.join(timeout=0.05)
    return not asked


def _read(folder: Path) -> Callable[[], dict[str, object]]:
    names = iter(range(9))

    def _call() -> dict[str, object]:
        file = folder / f"{next(names)}.txt"  # A new one, because a chat may cache a file.
        file.write_text("text", encoding="utf-8")
        return {"name": "read_file", "input": {"path": str(file)}}

    return _call


@pytest.mark.parametrize("kind", ["folders", "commands"])
def test_a_change_counts_in_a_chat_that_is_already_open(
    chosen: ModelServer, tmp_path: Path, kind: str
) -> None:
    """BB-622: an open chat still read the folder that the settings no longer allowed."""
    configure(chosen, "openai-compatible", "mine")
    work, allowed = tmp_path / "work", tmp_path / "allowed"
    work.mkdir()
    allowed.mkdir()
    set_tier("guided", allowed)
    item = {"folders": {"path": str(work)}, "commands": {"command": "uname"}}[kind]
    command = {"command": "uname", "cwd": str(allowed)}
    run: dict[str, object] = {"name": "run_terminal_command", "input": command}
    call = _read(work) if kind == "folders" else lambda: run

    with run_gateway() as gateway:
        chat = gateway.open_session()
        assert not _runs_without_asking(gateway, chosen, chat, call())

        gateway.http.post(f"/config/permissions/{kind}", json=item).raise_for_status()
        assert _runs_without_asking(gateway, chosen, chat, call())

        removal = gateway.http.request("DELETE", f"/config/permissions/{kind}", json=item)
        assert removal.json()["modified"] is True
        assert not _runs_without_asking(gateway, chosen, chat, call())


@pytest.mark.parametrize("kind", ["folders", "commands"])
def test_saving_a_removal_again_reaches_the_chat_that_could_not_restart(
    chosen: ModelServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """BB-738: the error said to save it again, and that changed nothing."""
    configure(chosen, "openai-compatible", "mine")
    work, allowed = tmp_path / "work", tmp_path / "allowed"
    work.mkdir()
    allowed.mkdir()
    set_tier("guided", allowed)
    item = {"folders": {"path": str(work)}, "commands": {"command": "uname"}}[kind]
    command = {"command": "uname", "cwd": str(allowed)}
    run: dict[str, object] = {"name": "run_terminal_command", "input": command}
    call = _read(work) if kind == "folders" else lambda: run

    def _fail(*_args: object) -> None:
        raise OSError("Too many open files")

    with run_gateway() as gateway:
        url = f"/config/permissions/{kind}"
        gateway.http.post(url, json=item).raise_for_status()
        chat = gateway.open_session()
        with monkeypatch.context() as patch:
            patch.setattr(gateway.runtime, "_boot_session_agent", _fail)
            removal = gateway.http.request("DELETE", url, json=item)
        assert removal.status_code == 503
        assert "Save it again" in removal.text

        gateway.http.request("DELETE", url, json=item).raise_for_status()

        assert not _runs_without_asking(gateway, chosen, chat, call())


def test_nothing_is_loaded_again_when_the_item_was_already_there(chosen: ModelServer) -> None:
    configure(chosen, "openai-compatible", "mine")
    set_tier("guided")

    with run_gateway() as gateway:
        gateway.open_session()
        boots = len(gateway.runtime.boots)
        gateway.http.post("/config/permissions/commands", json={"command": "git"})

        assert len(gateway.runtime.boots) == boots
