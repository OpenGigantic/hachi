"""The Permissions page shows the folders and commands in force, and can change each one."""

from __future__ import annotations

import tomllib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.core.config import get_hachi_paths, permissions_in_force
from hachi.core.security import PermissionGate
from tests.integration.gateway_restarts import Gateway, run_gateway, set_tier
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")


@pytest.fixture
def folder(chosen: ModelServer, tmp_path: Path) -> Path:
    """A folder that Hachi may use, in the guided tier."""
    configure(chosen, "openai-compatible", "mine")
    folder = (tmp_path / "work").resolve()
    folder.mkdir()
    set_tier("guided", folder)
    return folder


def _granted(gateway: Gateway) -> dict[str, Any]:
    return dict(gateway.http.get("/config").json()["permissions"]["granted"])


def _change(gateway: Gateway, method: str, kind: str, item: str) -> httpx.Response:
    name = {"folders": "path", "commands": "command"}[kind]
    return gateway.http.request(method, f"/config/permissions/{kind}", json={name: item})


def _gate() -> PermissionGate:
    return permissions_in_force().gate


def _edit_file(change: Callable[[str], str]) -> None:
    file = get_hachi_paths().permissions_file
    file.write_text(change(file.read_text(encoding="utf-8")), encoding="utf-8")


def test_the_settings_name_what_is_granted(folder: Path) -> None:
    """BB-631: after a reload, the page showed no folders and no commands."""
    with run_gateway() as gateway:
        granted = _granted(gateway)
        added = _change(gateway, "POST", "commands", "uname").json()

    assert granted["folders"] == [str(folder)]
    assert "git" in granted["commands"]
    assert (granted["all_folders"], granted["all_commands"]) == (False, False)
    assert granted["runs_commands"] is True
    assert added["granted"]["commands"] == [*granted["commands"], "uname"]


@pytest.mark.parametrize(
    ("tier", "everything", "runs_commands"),
    [("unrestricted", True, True), ("sandbox", False, False)],
)
def test_the_settings_tell_when_no_list_applies(
    folder: Path, tier: str, everything: bool, runs_commands: bool
) -> None:
    set_tier(tier)

    with run_gateway() as gateway:
        granted = _granted(gateway)
        added = _change(gateway, "POST", "folders", str(folder)).json()

    assert (granted["all_folders"], granted["all_commands"]) == (everything, everything)
    assert granted["runs_commands"] is runs_commands
    assert added["granted"]["all_folders"] is everything
    assert _gate().check_path(str(folder / "note.txt"), "read").allowed


def test_a_default_of_the_tier_can_be_removed(folder: Path) -> None:
    """BB-631: a folder that the file doesn't name stayed, and the page said it was removed."""
    lines = ("allowed_paths", "allowed_commands")
    _edit_file(
        lambda text: "\n".join(
            line for line in text.split("\n") if not line.strip().startswith(lines)
        )
    )

    with run_gateway() as gateway:
        before = _granted(gateway)
        for kind in ("folders", "commands"):
            removed = _change(gateway, "DELETE", kind, before[kind][0]).json()
            assert removed["modified"] is True
            assert removed["granted"][kind] == before[kind][1:]


def test_the_last_folder_can_be_removed_and_stays_removed(folder: Path) -> None:
    with run_gateway() as gateway:
        _change(gateway, "DELETE", "folders", str(folder)).raise_for_status()
        assert _granted(gateway)["folders"] == []

    assert not _gate().check_path(str(folder / "note.txt"), "read").allowed


@pytest.mark.parametrize(
    ("kind", "item"),
    [
        ("folders", "{folder}, more"),
        ("commands", "uname, whoami"),
        ("commands", "uname\nblocked_commands="),
        ("commands", "*"),
    ],
)
def test_an_item_that_the_file_would_read_as_something_else_is_refused(
    folder: Path, kind: str, item: str
) -> None:
    """BB-632: a folder with a comma allowed two others, and nobody could remove them."""
    before = get_hachi_paths().permissions_file.read_text(encoding="utf-8")

    with run_gateway() as gateway:
        refused = _change(gateway, "POST", kind, item.format(folder=folder.parent / "a"))

    assert refused.status_code == 400, refused.text
    assert get_hachi_paths().permissions_file.read_text(encoding="utf-8") == before


def test_an_item_with_a_comma_from_before_can_be_removed(folder: Path) -> None:
    """BB-632: the page answered that it was removed, and Hachi could still use both parts."""
    odd = folder.parent / "plans, 2026"
    _edit_file(lambda text: text.replace(str(folder), f"{folder}, {odd}"))

    with run_gateway() as gateway:
        assert len(_granted(gateway)["folders"]) == 3
        removed = _change(gateway, "DELETE", "folders", str(odd)).json()

    assert (removed["modified"], removed["granted"]["folders"]) == (True, [str(folder)])


def test_a_folder_is_removed_by_each_name_that_means_it(folder: Path) -> None:
    """BB-768: with other capitalization, nothing happened, and the folder stayed open."""
    other = folder.with_name("WORK")
    is_same = other.exists()  # As on most Macs and on Windows.

    with run_gateway() as gateway:
        removed = _change(gateway, "DELETE", "folders", str(other)).json()

    assert removed["modified"] is is_same
    assert removed["granted"]["folders"] == ([] if is_same else [str(folder)])
    assert _gate().check_path(str(folder / "note.txt"), "read").allowed is not is_same


def test_another_folder_that_looks_alike_stays(folder: Path) -> None:
    gone = folder.with_name("Gone")

    with run_gateway() as gateway:
        _change(gateway, "POST", "folders", str(gone)).raise_for_status()
        for item in (gone.with_name("gone"), folder.with_name("worker"), folder / "inside"):
            answer = _change(gateway, "DELETE", "folders", str(item)).json()
            assert answer["modified"] is False
        assert _granted(gateway)["folders"] == [str(folder), str(gone)]


def test_changes_at_the_same_time_are_all_kept(folder: Path) -> None:
    names = [f"tool{number}" for number in range(12)]

    with run_gateway() as gateway, ThreadPoolExecutor(12) as pool:
        for answer in pool.map(lambda name: _change(gateway, "POST", "commands", name), names):
            answer.raise_for_status()
        granted = _granted(gateway)["commands"]

    assert set(names) <= set(granted)


def test_a_file_that_cannot_be_read_is_left_alone(folder: Path) -> None:
    _edit_file(lambda _text: "allowed_paths=/\n")

    with run_gateway() as gateway:
        refused = _change(gateway, "POST", "folders", str(folder))

    assert refused.status_code == 400
    assert get_hachi_paths().permissions_file.read_text(encoding="utf-8") == "allowed_paths=/\n"


@pytest.fixture
def sibling(folder: Path) -> Path:
    """The folder ``trail`` next to ``trail `` with a space at the end, which is another one."""
    for name in ("trail", "trail "):
        (folder.parent / name).mkdir()
    return folder.parent / "trail"


def test_a_folder_with_a_space_at_the_end_does_not_open_its_sibling(
    folder: Path, sibling: Path
) -> None:
    """BB-662: the file drops the space, so Hachi could use a folder that nobody chose."""
    with run_gateway() as gateway:
        refused = _change(gateway, "POST", "folders", f"{sibling} ")

    assert refused.status_code == 400, refused.text
    assert repr(str(sibling)) in refused.json()["message"]
    assert not _gate().check_path(str(sibling / "note.txt"), "read").allowed


def test_a_link_to_a_folder_with_such_a_name_is_refused_too(folder: Path, sibling: Path) -> None:
    link = folder.parent / "link"
    link.symlink_to(f"{sibling} ")

    with run_gateway() as gateway:
        refused = _change(gateway, "POST", "folders", str(link))

    assert refused.status_code == 400, refused.text
    assert not _gate().check_path(str(sibling / "note.txt"), "read").allowed


def test_setup_refuses_such_a_folder_before_it_saves_anything(folder: Path, sibling: Path) -> None:
    """BB-662: setup trimmed the names of the folders it got."""
    files = (get_hachi_paths().permissions_file, get_hachi_paths().global_config_toml)
    before = [file.read_bytes() for file in files]
    answers = {"permission_tier": "unrestricted", "allowed_paths": [str(folder), f"{sibling} "]}

    with run_gateway() as gateway:
        plan = {"tier": "lightning", "answers": answers}
        refused = gateway.http.post("/setup/apply", json={"plan": plan})

    assert refused.status_code == 400, refused.text
    assert [file.read_bytes() for file in files] == before


def test_an_always_allow_rule_keeps_the_name_as_it_is(folder: Path, sibling: Path) -> None:
    """BB-662: a rule for the folder with the space was saved for its sibling."""
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        rule = {"request": f"{sibling} ", "action": "read"}
        saved = gateway.http.post(f"/sessions/{session_id}/permissions/always-allow", json=rule)

    assert saved.status_code == 200, saved.text
    settings = tomllib.loads(get_hachi_paths().global_config_toml.read_text(encoding="utf-8"))
    assert settings["always_allow"] == [rule]
