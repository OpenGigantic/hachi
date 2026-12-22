"""Choosing a permission tier, in every place where a person can choose one.

Each test uses the real entry point: the command line, or the HTTP routes behind the web UI
and the terminal UI.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.gateway_server import _build_gateway_control_plane
from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.gateway.fastapi_app import create_gateway_app

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")

Choose = Callable[[str], None]


def _run(*arguments: str) -> str:
    result = CliRunner().invoke(app, list(arguments))
    assert result.exit_code == 0, result.output
    return result.output


def _gateway() -> TestClient:
    runtime = _InProcessGatewayRuntime()
    return TestClient(
        create_gateway_app(_build_gateway_control_plane(runtime=runtime, support=runtime))
    )


def _choose_on_the_command_line(tier: str) -> None:
    _run("permissions", "--tier", tier)


def _choose_in_settings(tier: str) -> None:
    """Both UIs change the tier with this request."""
    response = _gateway().put("/config/permissions", json={"permissions": {"tier": tier}})
    assert response.status_code == 200, response.text


def _choose_in_web_setup(tier: str) -> None:
    answers = {"provider": {"kind": "ollama", "model": "llama3.1"}, "permission_tier": tier}
    plan = {"tier": "lightning", "steps": ["provider", "safety", "finish"], "answers": answers}
    response = _gateway().post("/setup/apply", json={"plan": plan})
    assert response.status_code == 200, response.text


def _choose_in_the_setup_wizard(tier: str) -> None:
    _run("quickstart", "--provider", "ollama", "--model", "llama3.1", "--tier", tier, "--yes")


_EDITING_CHOICES = {
    "hachi permissions": _choose_on_the_command_line,
    "settings page": _choose_in_settings,
    "web setup": _choose_in_web_setup,
    "setup wizard": _choose_in_the_setup_wizard,
}
every_way = pytest.mark.parametrize("choose", _EDITING_CHOICES.values(), ids=_EDITING_CHOICES)


def _gate() -> PermissionGate:
    return PermissionGate(get_hachi_paths().permissions_file)


def _default_folder(tier: str, key: str, index: int) -> str:
    """Return a folder that *tier* lists by default, as Hachi writes it."""
    match = re.search(rf"(?m)^{key}=(.*)$", generate_permissions_og(tier))
    assert match is not None
    return match[1].split(", ")[index]


def _write_rules(tier: str, **values: str) -> str:
    """Save the permissions file that Hachi writes for *tier*, with the user's edits in it."""
    rules = generate_permissions_og(tier)
    for key, value in values.items():
        rules, count = re.subn(rf"(?m)^{key}=.*$", lambda _match, k=key, v=value: f"{k}={v}", rules)
        assert count >= 1, key
    path = get_hachi_paths().permissions_file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rules, encoding="utf-8")
    settings = f'[permissions]\ntier = "{tier}"\n'
    get_hachi_paths().global_config_toml.write_text(settings, encoding="utf-8")
    return rules


class TestTheUsersRulesSurvive:
    """BB-371: choosing a tier replaced the whole file."""

    @every_way
    @pytest.mark.parametrize(
        ("old", "new"),
        [("guided", "unrestricted"), ("unrestricted", "guided"), ("guided", "sandbox")],
    )
    def test_folders_and_commands_stay(
        self, choose: Choose, tmp_path: Path, old: str, new: str
    ) -> None:
        work, private = tmp_path / "work", tmp_path / "work" / "private"
        private.mkdir(parents=True)
        blocked = f"{Path.home() / '.ssh'}, {private}"
        _write_rules(
            old,
            allowed_paths=str(work),
            blocked_paths=blocked,
            allowed_commands="ls, cat, pytest",
            timeout="45",
        )

        choose(new)

        gate = _gate()
        assert gate.tier == new
        assert gate.get_allowed_paths() == [work]
        assert gate.check_path(str(work / "a.txt"), "read").allowed
        assert not gate.check_path(str(private / "a.txt"), "read").allowed
        assert gate.terminal_timeout == 45
        assert "allowed_commands=ls, cat, pytest" in _saved_rules()

    @every_way
    @pytest.mark.parametrize("is_blocked_by_default", [True, False])
    def test_no_blocked_folder_becomes_reachable(
        self, choose: Choose, tmp_path: Path, is_blocked_by_default: bool
    ) -> None:
        _write_rules("guided")
        target = tmp_path / "private"
        if is_blocked_by_default:
            target = Path(_default_folder("guided", "blocked_paths", -1))
        _run("permissions", "--block", str(target))

        for tier in ("unrestricted", "sandbox", "guided", "unrestricted"):
            choose(tier)
            assert not _gate().check_path(str(target / "a.txt"), "read").allowed, tier

    @every_way
    def test_limits_survive_a_walk_through_every_tier(self, choose: Choose) -> None:
        """The terminal UI's T key walks through the tiers, so a value can match a default."""
        desktop = _default_folder("sandbox", "allowed_paths", 0)
        _write_rules("guided", allowed_paths=desktop, allow_write="false")

        for tier in ("unrestricted", "sandbox", "guided"):
            choose(tier)

        assert _gate().get_allowed_paths() == [Path(desktop).resolve()]
        assert not _gate().check_path(f"{desktop}/a.txt", "write").allowed

    @every_way
    def test_comments_and_other_sections_stay(self, choose: Choose) -> None:
        rules = _write_rules("guided")
        added = "\n# My servers.\n::node[mcp_servers]\n::config\nallowed_servers=notes\n"
        get_hachi_paths().permissions_file.write_text(rules + added, encoding="utf-8")

        choose("sandbox")

        assert added in _saved_rules()
        assert _gate().is_mcp_server_allowed("notes").allowed

    @every_way
    @pytest.mark.parametrize("old", ["sandbox", "guided", "unrestricted"])
    @pytest.mark.parametrize("new", ["sandbox", "guided", "unrestricted"])
    def test_a_file_without_edits_gets_the_new_tiers_rules(
        self, choose: Choose, old: str, new: str
    ) -> None:
        _write_rules(old)

        choose(new)

        fresh = get_hachi_paths().config_dir / "fresh.og"
        fresh.write_text(generate_permissions_og(new), encoding="utf-8")
        expected, actual = PermissionGate(fresh), _gate()
        assert actual.summary == expected.summary
        assert actual._term == expected._term
        assert set(expected._fs.blocked_paths) <= set(actual._fs.blocked_paths)

    def test_the_command_line_says_what_it_kept(self, tmp_path: Path) -> None:
        _write_rules("guided", allowed_paths=str(tmp_path), allowed_commands="ls, pytest")

        output = _run("permissions", "--tier", "unrestricted")

        assert "Kept your settings: allowed folders, allowed commands" in " ".join(output.split())

    @every_way
    def test_an_unreadable_file_is_kept_as_a_copy(self, choose: Choose, tmp_path: Path) -> None:
        private = tmp_path / "private"
        broken = f"tier=guided\nblocked_paths={private}\n"
        path = get_hachi_paths().permissions_file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(broken, encoding="utf-8")

        choose("unrestricted")

        assert path.with_name("device-permissions.og.bak").read_text(encoding="utf-8") == broken
        assert _gate().tier == "unrestricted"
        assert not _gate().check_path(str(private / "a.txt"), "read").allowed

    def test_setup_with_chosen_folders_keeps_the_other_rules(self, tmp_path: Path) -> None:
        private, work = tmp_path / "private", tmp_path / "work"
        _write_rules("guided", blocked_paths=str(private), allowed_commands="ls, pytest")
        answers = {"permission_tier": "guided", "allowed_paths": [str(work)]}
        plan = {"tier": "lightning", "steps": ["safety"], "answers": answers}

        assert _gateway().post("/setup/apply", json={"plan": plan}).status_code == 200

        assert _gate().get_allowed_paths() == [work]
        assert not _gate().check_path(str(private), "read").allowed
        assert "allowed_commands=ls, pytest" in _saved_rules()


def _saved_rules() -> str:
    return get_hachi_paths().permissions_file.read_text(encoding="utf-8")
