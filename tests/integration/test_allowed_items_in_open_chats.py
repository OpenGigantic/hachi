"""A folder or command that a person allows or removes in the settings counts in open chats."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from hachi.core.config import get_hachi_paths
from tests.integration.gateway_restarts import Gateway, pending, run_gateway, set_tier
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

_EDITOR = "/authoring/targets/device-permissions.og"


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


def _save_in_the_editor(gateway: Gateway, _server: ModelServer, text: str) -> httpx.Response:
    loaded = gateway.http.get(_EDITOR).json()["source"]
    return gateway.http.post(f"{_EDITOR}/source", json={"content": text, "original": loaded})


def _generate_and_apply(gateway: Gateway, server: ModelServer, text: str) -> httpx.Response:
    server.title = text  # What the stand-in answers when a request doesn't stream.
    gateway.http.post(f"{_EDITOR}/generate", json={"prompt": "Change it."}).raise_for_status()
    return gateway.http.post(f"{_EDITOR}/apply", json={})


def _undo_a_change(gateway: Gateway, server: ModelServer, text: str) -> httpx.Response:
    file = get_hachi_paths().permissions_file
    before = file.read_text(encoding="utf-8")
    file.write_text(text, encoding="utf-8")
    _generate_and_apply(gateway, server, before)
    return gateway.http.post(f"{_EDITOR}/revert", json={})


@pytest.mark.parametrize("save", [_save_in_the_editor, _generate_and_apply, _undo_a_change])
@pytest.mark.parametrize("change", ["block", "tier"])
def test_a_change_in_the_editor_counts_in_a_chat_that_is_already_open(
    chosen: ModelServer,
    tmp_path: Path,
    change: str,
    save: Callable[[Gateway, ModelServer, str], httpx.Response],
) -> None:
    """BB-764: the open chat still used a folder that the file blocked."""
    configure(chosen, "openai-compatible", "mine")
    work = tmp_path / "work"
    work.mkdir()
    set_tier("guided", work)
    text = get_hachi_paths().permissions_file.read_text(encoding="utf-8")
    new = {"block": ("blocked_paths=", f"blocked_paths={work}, "), "tier": ("guided", "sandbox")}
    write = {"path": str(work / "new.txt"), "content": "text"}

    with run_gateway() as gateway:
        chat = gateway.open_session()
        save(gateway, chosen, text.replace(*new[change])).raise_for_status()

        chosen.calls = [{"name": "write_file", "input": write}]
        gateway.say(chat, "Go on.")

    assert not (work / "new.txt").exists()


def test_saving_in_the_editor_again_reaches_the_chat_that_could_not_restart(
    chosen: ModelServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(chosen, "openai-compatible", "mine")
    work = tmp_path / "work"
    work.mkdir()
    set_tier("guided", work)
    call = _read(work)

    def _fail(*_args: object) -> None:
        raise OSError("Too many open files")

    with run_gateway() as gateway:
        chat = gateway.open_session()
        loaded = gateway.http.get(_EDITOR).json()["source"]
        blocked = loaded.replace("blocked_paths=", f"blocked_paths={work}, ")
        body = {"content": blocked, "original": loaded}
        with monkeypatch.context() as patch:
            patch.setattr(gateway.runtime, "_boot_session_agent", _fail)
            failed = gateway.http.post(f"{_EDITOR}/source", json=body)
        assert failed.status_code == 503
        assert "Save it again" in failed.text

        gateway.http.post(f"{_EDITOR}/source", json=body).raise_for_status()

        chosen.calls = [call()]
        gateway.say(chat, "Go on.")
    assert "Permission Denied" in chosen.requests[-1]["body"]


def test_a_generated_change_can_be_applied_again_and_undone_after_a_chat_could_not_restart(
    chosen: ModelServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second try said "No pending proposal", although the first one asked for it."""
    configure(chosen, "openai-compatible", "mine")
    set_tier("guided", tmp_path)

    def _fail(*_args: object) -> None:
        raise OSError("Too many open files")

    with run_gateway() as gateway:
        gateway.open_session()
        file = get_hachi_paths().permissions_file
        before = file.read_text(encoding="utf-8")
        blocked = before.replace("blocked_paths=", f"blocked_paths={tmp_path}, ")
        with monkeypatch.context() as patch:
            patch.setattr(gateway.runtime, "_boot_session_agent", _fail)
            assert _generate_and_apply(gateway, chosen, blocked).status_code == 503

        gateway.http.post(f"{_EDITOR}/apply", json={}).raise_for_status()
        assert file.read_text(encoding="utf-8").strip() == blocked.strip()
        gateway.http.post(f"{_EDITOR}/revert", json={}).raise_for_status()

    assert file.read_text(encoding="utf-8") == before


def test_a_tier_that_is_saved_in_the_settings_file_counts_in_an_open_chat(
    chosen: ModelServer, tmp_path: Path
) -> None:
    """BB-770: only a new chat got the stricter tier that the editor had saved."""
    configure(chosen, "openai-compatible", "mine")
    set_tier("guided", tmp_path)
    url = f"/authoring/targets/{get_hachi_paths().global_config_toml.name}"
    write = {"path": str(tmp_path / "new.txt"), "content": "text"}

    with run_gateway() as gateway:
        chat = gateway.open_session()
        boots = len(gateway.runtime.boots)
        loaded = gateway.http.get(url).json()["source"]
        body = {"content": f"{loaded}\n# A comment.\n", "original": loaded}
        gateway.http.post(f"{url}/source", json=body).raise_for_status()
        assert len(gateway.runtime.boots) == boots  # It changes nothing for a chat.

        loaded = body["content"]
        body = {"content": f'{loaded}\n[permissions]\ntier = "sandbox"\n', "original": loaded}
        gateway.http.post(f"{url}/source", json=body).raise_for_status()

        chosen.calls = [{"name": "write_file", "input": write}]
        gateway.say(chat, "Go on.")

    assert not (tmp_path / "new.txt").exists()


@pytest.mark.parametrize(
    ("mistake", "named"),
    [("[permissions\n", "line"), ('[permissions]\ntier = "strict"\n', "permissions.tier")],
    ids=["not TOML", "unknown tier"],
)
def test_the_editor_does_not_save_settings_that_hachi_cannot_use(
    chosen: ModelServer, tmp_path: Path, mistake: str, named: str
) -> None:
    """They were saved, no new chat could start, and the message didn't name the mistake."""
    configure(chosen, "openai-compatible", "mine")
    set_tier("guided", tmp_path)
    file = get_hachi_paths().global_config_toml
    before = file.read_text(encoding="utf-8")

    with run_gateway() as gateway:
        gateway.open_session()
        body = {"content": f"{before}\n{mistake}", "original": before}
        answer = gateway.http.post(f"/authoring/targets/{file.name}/source", json=body)

    assert answer.status_code == 400
    assert "nothing was saved" in answer.json()["message"]
    assert named in answer.json()["message"]
    assert file.read_text(encoding="utf-8") == before


def test_undoing_a_change_that_was_in_the_file_already_keeps_the_file(
    chosen: ModelServer, tmp_path: Path
) -> None:
    """It went back to the text from before an earlier change, without a later edit."""
    configure(chosen, "openai-compatible", "mine")
    set_tier("guided", tmp_path)
    file = get_hachi_paths().permissions_file
    first = file.read_text(encoding="utf-8")

    with run_gateway() as gateway:
        _generate_and_apply(gateway, chosen, f"{first}\n# One.\n").raise_for_status()
        edited = f"{first}\n# Two, by hand."  # The way that Hachi saves a model's answer.
        file.write_text(edited, encoding="utf-8")
        _generate_and_apply(gateway, chosen, edited).raise_for_status()

        gateway.http.post(f"{_EDITOR}/revert", json={}).raise_for_status()

    assert file.read_text(encoding="utf-8") == edited


def test_a_skill_saved_in_the_editor_leaves_the_open_chats_alone(chosen: ModelServer) -> None:
    configure(chosen, "openai-compatible", "mine")
    set_tier("guided")

    with run_gateway() as gateway:
        gateway.open_session()
        boots = len(gateway.runtime.boots)
        targets = gateway.http.get("/authoring/targets").json()
        skill = next(target["name"] for target in targets if target["kind"] == "skill")
        source = gateway.http.get(f"/authoring/targets/{skill}").json()["source"]
        url = f"/authoring/targets/{skill}/source"
        gateway.http.post(url, json={"content": f"{source}\n"}).raise_for_status()

        assert len(gateway.runtime.boots) == boots
