"""Programs that change the permissions at the same moment don't undo each other's changes."""

from __future__ import annotations

import os
import stat
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import (
    get_hachi_paths,
    permissions_in_force,
    save_permission_tier,
    write_first_permissions,
)
from hachi.core.storage import file_lock
from tests.integration.gateway_restarts import Gateway, run_gateway
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

Change = Callable[[Gateway, Path], None]

needs_modes = pytest.mark.skipif(os.name == "nt", reason="Windows has no file modes.")


def _run(*command: str) -> None:
    result = CliRunner().invoke(app, list(command))
    assert result.exit_code == 0, result.output


def _block(_gateway: Gateway, folder: Path) -> None:
    _run("permissions", "--block", str(folder))


def _set_tier_in_the_terminal(_gateway: Gateway, _folder: Path) -> None:
    _run("permissions", "--tier", "unrestricted")


def _set_tier_with_config_set(_gateway: Gateway, _folder: Path) -> None:
    _run("config-set", "safety_tier", "unrestricted")


def _allow_in_the_web_ui(gateway: Gateway, folder: Path) -> None:
    answer = gateway.http.post("/config/permissions/folders", json={"path": str(folder)})
    assert answer.status_code == 200, answer.text


def _set_tier_in_the_web_ui(gateway: Gateway, _folder: Path) -> None:
    answer = gateway.http.put("/config/permissions", json={"permissions": {"tier": "unrestricted"}})
    assert answer.status_code == 200, answer.text


def _set_up_again(gateway: Gateway, folder: Path) -> None:
    answers = {"permission_tier": "guided", "allowed_paths": [str(folder)]}
    plan = {"tier": "lightning", "answers": answers}
    answer = gateway.http.post("/setup/apply", json={"plan": plan})
    assert answer.status_code == 200, answer.text


def _is_blocked(folder: Path) -> bool:
    return not permissions_in_force().gate.check_path(str(folder / "a.txt"), "read").allowed


@pytest.fixture
def permissions_file(chosen: ModelServer) -> Path:
    configure(chosen, "openai-compatible", "mine")
    save_permission_tier("guided")
    return get_hachi_paths().permissions_file


@pytest.mark.parametrize(
    "change",
    [
        _block,
        _set_tier_in_the_terminal,
        _set_tier_with_config_set,
        _allow_in_the_web_ui,
        _set_tier_in_the_web_ui,
        _set_up_again,
    ],
)
def test_a_change_waits_for_the_one_before_it(
    permissions_file: Path, tmp_path: Path, change: Change
) -> None:
    """BB-664: a folder that somebody blocked at the same moment stayed open."""
    private = tmp_path / "private"

    with run_gateway() as gateway, ThreadPoolExecutor(1) as pool:
        with file_lock(permissions_file):
            before = permissions_file.read_text(encoding="utf-8")
            running = pool.submit(change, gateway, tmp_path / "another")
            # Without the lock, the change is done long before this ends.
            threading.Event().wait(0.5)
            assert permissions_file.read_text(encoding="utf-8") == before
            blocked = before.replace("blocked_paths=", f"blocked_paths={private}, ", 1)
            assert blocked != before
            permissions_file.write_text(blocked, encoding="utf-8")
        running.result(timeout=20)

    assert _is_blocked(private)


def test_the_editor_of_the_web_ui_waits_too(permissions_file: Path) -> None:
    """BB-664: it wrote the file while another change was on its way."""
    text = permissions_file.read_text(encoding="utf-8")
    edited = f"{text}\n<!-- mine -->\n"

    with run_gateway() as gateway, ThreadPoolExecutor(1) as pool:
        with file_lock(permissions_file):
            url = f"/authoring/targets/{permissions_file.name}/source"
            running = pool.submit(gateway.http.post, url, json={"content": edited})
            threading.Event().wait(0.5)
            assert permissions_file.read_text(encoding="utf-8") == text
        assert running.result(timeout=20).status_code == 200

    assert permissions_file.read_text(encoding="utf-8") == edited


def _save_in_the_editor(gateway: Gateway, name: str, loaded: str) -> httpx.Response:
    body = {"content": f"{loaded}\n<!-- mine -->\n", "original": loaded}
    return gateway.http.post(f"/authoring/targets/{name}/source", json=body)


def _apply_the_proposal(gateway: Gateway, name: str, _loaded: str) -> httpx.Response:
    return gateway.http.post(f"/authoring/targets/{name}/apply", json={})


@pytest.mark.parametrize(
    ("save", "advice"),
    [
        (_save_in_the_editor, "This file changed since you opened it. Load it again."),
        (
            _apply_the_proposal,
            "This file changed since the change was generated. Generate it again.",
        ),
    ],
)
def test_the_editor_does_not_undo_what_changed_since_it_was_opened(
    chosen: ModelServer,
    permissions_file: Path,
    tmp_path: Path,
    save: Callable[[Gateway, str, str], httpx.Response],
    advice: str,
) -> None:
    """BB-763: a folder that was blocked in a terminal meanwhile was open again."""
    private = tmp_path / "private"
    url = f"/authoring/targets/{permissions_file.name}"

    with run_gateway() as gateway:
        loaded = gateway.http.get(url).json()["source"]
        chosen.title = f"{loaded}\n<!-- mine -->"
        prompt = {"prompt": "Add a comment."}
        gateway.http.post(f"{url}/generate", json=prompt).raise_for_status()
        _block(gateway, private)
        blocked = permissions_file.read_text(encoding="utf-8")

        answer = save(gateway, permissions_file.name, loaded)

        assert (answer.status_code, answer.json()["code"]) == (409, "conflict")
        assert answer.json()["message"] == advice
        assert permissions_file.read_text(encoding="utf-8") == blocked
        assert _is_blocked(private)

        loaded = gateway.http.get(url).json()["source"]
        assert _save_in_the_editor(gateway, permissions_file.name, loaded).status_code == 200
    assert _is_blocked(private)


@pytest.mark.parametrize("line_end", ["\r\n", "\r"])
def test_a_proposal_with_other_line_ends_can_be_undone(
    chosen: ModelServer, permissions_file: Path, line_end: str
) -> None:
    """The file gives each line end back as one kind, so it looked like a later change."""
    before = permissions_file.read_text(encoding="utf-8")
    chosen.title = f"{before}\n<!-- mine -->".replace("\n", line_end)
    url = f"/authoring/targets/{permissions_file.name}"

    with run_gateway() as gateway:
        for step in ("generate", "apply", "revert"):
            body = {"prompt": "Add a comment."}
            gateway.http.post(f"{url}/{step}", json=body).raise_for_status()

    assert permissions_file.read_text(encoding="utf-8") == before


def test_undoing_a_proposal_does_not_undo_a_later_change(
    chosen: ModelServer, permissions_file: Path, tmp_path: Path
) -> None:
    before = permissions_file.read_text(encoding="utf-8")
    chosen.title = f"{before}\n<!-- mine -->"
    url = f"/authoring/targets/{permissions_file.name}"

    with run_gateway() as gateway:
        for step in ("generate", "apply", "revert", "generate", "apply"):
            body = {"prompt": "Add a comment."}
            gateway.http.post(f"{url}/{step}", json=body).raise_for_status()
        _block(gateway, tmp_path / "private")

        answer = gateway.http.post(f"{url}/revert", json={})

    assert answer.status_code == 409
    assert "since the change was applied" in answer.json()["message"]
    assert _is_blocked(tmp_path / "private")


def test_the_terminal_and_the_web_ui_keep_each_others_folders(
    permissions_file: Path, tmp_path: Path
) -> None:
    """BB-664: one in 60 changes was lost, and two requests at once could both get a 400."""
    blocked = [tmp_path / f"blocked{number}" for number in range(15)]
    allowed = [tmp_path / f"allowed{number}" for number in range(30)]

    with run_gateway() as gateway, ThreadPoolExecutor(5) as pool:
        # The CLI runner replaces the standard streams, so only one thread uses it.
        terminal = pool.submit(lambda: [_block(gateway, folder) for folder in blocked])
        list(pool.map(lambda folder: _allow_in_the_web_ui(gateway, folder), allowed))
        terminal.result(timeout=60)

    assert all(_is_blocked(folder) for folder in blocked)
    assert not any(_is_blocked(folder) for folder in allowed)


def test_tiers_chosen_at_the_same_time_leave_one_in_both_files(permissions_file: Path) -> None:
    """The permissions lock comes before the one of the settings, or this would hang."""

    def _choose(tier: str) -> None:
        answer = gateway.http.put("/config/permissions", json={"permissions": {"tier": tier}})
        assert answer.status_code == 200, answer.text

    with run_gateway() as gateway, ThreadPoolExecutor(5) as pool:
        terminal = pool.submit(
            lambda: [_run("permissions", "--tier", tier) for tier in ["sandbox", "guided"] * 5]
        )
        list(pool.map(_choose, ["guided", "sandbox", "unrestricted"] * 5))
        terminal.result(timeout=60)

    assert permissions_in_force().notice is None


@needs_modes
@pytest.mark.parametrize("mode", [0o600, 0o640])
@pytest.mark.parametrize(
    "change", [_block, _set_tier_in_the_terminal, _allow_in_the_web_ui, _set_tier_in_the_web_ui]
)
def test_a_change_keeps_the_mode_of_the_file(
    permissions_file: Path, tmp_path: Path, change: Change, mode: int
) -> None:
    """BB-665: a new tier let every user of the computer read the file."""
    permissions_file.chmod(mode)

    with run_gateway() as gateway:
        change(gateway, tmp_path / "another")

    assert stat.S_IMODE(permissions_file.stat().st_mode) == mode


@needs_modes
@pytest.mark.parametrize(
    "create",
    [
        lambda: save_permission_tier("guided"),
        lambda: write_first_permissions(get_hachi_paths(), "guided"),
    ],
    ids=["tier", "first start"],
)
def test_a_new_file_is_only_for_its_owner(create: Callable[[], None]) -> None:
    """BB-665: every user of the computer could read the first file too."""
    create()

    assert stat.S_IMODE(get_hachi_paths().permissions_file.stat().st_mode) == 0o600


@needs_modes
@pytest.mark.parametrize("change", [_block, _set_tier_in_the_terminal])
def test_a_linked_file_changes_where_it_is(
    permissions_file: Path, tmp_path: Path, change: Change
) -> None:
    kept_elsewhere = tmp_path / "dotfiles.og"
    permissions_file.replace(kept_elsewhere)
    permissions_file.symlink_to(kept_elsewhere)
    before = kept_elsewhere.read_text(encoding="utf-8")

    with run_gateway() as gateway:
        change(gateway, tmp_path / "another")

    assert permissions_file.is_symlink()
    assert kept_elsewhere.read_text(encoding="utf-8") != before
