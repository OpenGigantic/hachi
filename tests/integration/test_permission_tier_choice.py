"""Choosing a permission tier, in every place where a person can choose one.

Each test uses the real entry point: the command line, or the HTTP routes behind the web UI
and the terminal UI.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hachi.cli.first_run import _interactive_first_run_setup
from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.gateway_server import _build_gateway_control_plane
from hachi.cli.main import app
from hachi.core.config import OnboardingService, get_hachi_paths
from hachi.core.llm import Message
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.gateway.control_plane import ConnectRequest
from hachi.gateway.fastapi_app import create_gateway_app
from hachi.gateway.orchestrator import AgentSession, boot_agent

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")

Choose = Callable[[str], None]


def _run(*arguments: str, answers: str | None = None) -> str:
    result = CliRunner().invoke(app, list(arguments), input=answers)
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


def _choose_with_config_set(tier: str) -> None:
    _run("config-set", "safety_tier", tier)


def _choose_after_a_reset(tier: str) -> None:
    number = ["sandbox", "guided", "unrestricted"].index(tier) + 1
    _run("permissions", "--reset", answers=f"{number}\n\n")


_EDITING_CHOICES = {
    "hachi permissions": _choose_on_the_command_line,
    "settings page": _choose_in_settings,
    "web setup": _choose_in_web_setup,
    "setup wizard": _choose_in_the_setup_wizard,
}
every_way = pytest.mark.parametrize("choose", _EDITING_CHOICES.values(), ids=_EDITING_CHOICES)


_ALL_CHOICES = {
    **_EDITING_CHOICES,
    "config-set": _choose_with_config_set,
    "permissions reset": _choose_after_a_reset,
}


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


def _save_settings(text: str) -> None:
    path = get_hachi_paths().global_config_toml
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _tier_of_next_session() -> str:
    session = boot_agent()
    try:
        return str(session.permission_gate.tier)
    finally:
        session.shutdown()


def _words(text: str) -> str:
    """Undo the line wrapping and borders of terminal output."""
    return " ".join(re.sub("[│╭╮╰╯─]", " ", text).split())


def _shown() -> dict[str, tuple[str, str]]:
    """Return the tier, and the text around it, in each place that shows it."""
    report = json.loads(_run("doctor", "--json"))
    permissions = _gateway().get("/config").json()["permissions"]
    panel = _words(_run("permissions"))
    tier = re.search(r"Tier (\w+)", panel)
    assert tier is not None, panel
    return {
        "hachi permissions": (tier[1].lower(), panel),
        "hachi doctor --json": (report["permissions_tier"], str(report.get("permissions_notice"))),
        "hachi doctor": (report["permissions_tier"], _words(_run("doctor"))),
        "both UIs": (permissions["tier"], str(permissions.get("tier_notice"))),
    }


class TestTheTierInForce:
    """BB-369: a tier saved in settings.toml changed nothing when a permissions file existed."""

    @pytest.mark.parametrize("choose", _ALL_CHOICES.values(), ids=_ALL_CHOICES)
    @pytest.mark.parametrize(
        ("old", "new"),
        [("guided", "sandbox"), ("unrestricted", "sandbox"), ("sandbox", "guided")],
    )
    def test_a_chosen_tier_applies_to_the_next_session(
        self, choose: Choose, old: str, new: str
    ) -> None:
        _write_rules(old)

        choose(new)

        assert _tier_of_next_session() == new
        assert {tier for tier, _text in _shown().values()} == {new}
        assert not any("says" in text for _tier, text in _shown().values())

    @pytest.mark.parametrize(
        ("in_settings", "in_file", "in_force"),
        [
            ("sandbox", "guided", "sandbox"),
            ("sandbox", "unrestricted", "sandbox"),
            ("guided", "unrestricted", "guided"),
            ("unrestricted", "guided", "guided"),
            ("guided", "sandbox", "sandbox"),
        ],
    )
    def test_the_stricter_tier_applies_when_a_hand_edit_disagrees(
        self, in_settings: str, in_file: str, in_force: str
    ) -> None:
        _write_rules(in_file)
        _save_settings(f'[permissions]\ntier = "{in_settings}"\n')

        assert _tier_of_next_session() == in_force
        for place, (tier, text) in _shown().items():
            assert tier == in_force, place
            assert f"settings.toml says {in_settings}" in text, place
            assert f"device-permissions.og says {in_file}" in text, place
            assert "To settle it, choose a tier" in text, place

    def test_the_rules_of_the_stricter_tier_apply_too(self, tmp_path: Path) -> None:
        _write_rules("unrestricted")
        _save_settings('[permissions]\ntier = "guided"\n')

        session = boot_agent()
        try:
            gate = session.permission_gate
            assert not gate.check_path(str(tmp_path / "a.txt"), "read").allowed
            assert not gate.check_command("shutdown now").allowed
        finally:
            session.shutdown()

    @pytest.mark.parametrize("tier", ["sandbox", "guided", "unrestricted"])
    def test_the_file_decides_when_the_settings_name_no_tier(self, tier: str) -> None:
        _write_rules(tier)
        _save_settings("[agent]\nmax_tokens = 4096\n")

        _run("config-set", "max_tokens", "2048")

        assert {(shown, "says" in text) for shown, text in _shown().values()} == {(tier, False)}
        assert _tier_of_next_session() == tier

    def test_the_audit_finds_an_unrestricted_tier_that_only_the_file_names(self) -> None:
        _write_rules("unrestricted")
        _save_settings("[agent]\nmax_tokens = 4096\n")

        findings = json.loads(_run("security-audit", "--json"))["findings"]

        assert "permissions.unrestricted_tier" in {finding["check_id"] for finding in findings}

    @pytest.mark.parametrize("tier", ["sandbox", "guided", "unrestricted"])
    def test_without_a_permissions_file_the_settings_decide(self, tier: str) -> None:
        """A missing file names no tier, so nobody chose a stricter one."""
        _save_settings(f'[permissions]\ntier = "{tier}"\n')

        shown = _shown()

        assert {(named, "says" in text) for named, text in shown.values()} == {(tier, False)}
        assert _tier_of_next_session() == tier
        assert _gate().tier == tier

    def test_a_missing_file_means_sandbox_if_the_settings_name_no_tier_either(self) -> None:
        _run("setup")
        get_hachi_paths().permissions_file.unlink()
        _save_settings("[agent]\nmax_tokens = 4096\n")

        assert _tier_of_next_session() == "sandbox"
        permissions = _gateway().get("/config").json()["permissions"]
        assert permissions["tier"] == "sandbox"

    def test_the_environment_decides_no_tier_for_a_missing_file(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """BB-369: the environment can only make the tier stricter."""
        _save_settings("[agent]\nmax_tokens = 4096\n")
        monkeypatch.setenv("HACHI_PERMISSION_TIER", "unrestricted")

        assert "Hachi uses the sandbox tier" in _words(_run("permissions"))
        assert _tier_of_next_session() == "guided"  # The first session saves the default.

    @pytest.mark.parametrize("settings", ["[permissions\ntier = 'sandbox'", b"\xff\xfe"])
    def test_an_unreadable_settings_file_means_sandbox(self, settings: str | bytes) -> None:
        _write_rules("unrestricted")
        data = settings if isinstance(settings, bytes) else settings.encode()
        get_hachi_paths().global_config_toml.write_bytes(data)

        assert "Tier Sandbox" in _words(_run("permissions"))
        assert "settings.toml can't be read" in _words(_run("permissions"))
        assert "Fix settings.toml" in _words(_run("permissions"))

    @pytest.mark.parametrize(
        ("in_environment", "in_force", "advice"),
        [
            ("sandbox", "sandbox", "Unset HACHI_PERMISSION_TIER"),
            ("unrestricted", "guided", "can make the tier stricter, not looser"),
            ("nonsense", "sandbox", "Unset HACHI_PERMISSION_TIER"),
        ],
    )
    def test_the_environment_can_only_make_the_tier_stricter(
        self, monkeypatch: pytest.MonkeyPatch, in_environment: str, in_force: str, advice: str
    ) -> None:
        _write_rules("guided")
        monkeypatch.setenv("HACHI_PERMISSION_TIER", in_environment)

        panel = _words(_run("permissions"))

        assert f"Tier {in_force.capitalize()}" in panel
        assert f"HACHI_PERMISSION_TIER says {in_environment}" in panel
        assert advice in panel

    def test_a_tier_from_the_environment_is_not_saved_with_another_setting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_rules("guided")
        monkeypatch.setenv("HACHI_PERMISSION_TIER", "sandbox")

        _run("config-set", "max_tokens", "2048")
        monkeypatch.delenv("HACHI_PERMISSION_TIER")

        assert _tier_of_next_session() == "guided"

    def test_changing_the_provider_does_not_loosen_the_tier(self) -> None:
        """Setup starts from the tier in force, not from what settings.toml says."""
        _write_rules("sandbox")
        _save_settings('[permissions]\ntier = "guided"\n')

        _run("quickstart", "--provider", "ollama", "--model", "llama3.1", "--yes")

        assert _tier_of_next_session() == "sandbox"

    def test_running_setup_again_keeps_the_tier_in_force(self) -> None:
        """`hachi setup` without --permission-tier used to choose guided for the user."""
        _write_rules("sandbox")

        shown = _run("setup")

        assert _tier_of_next_session() == "sandbox"
        assert "Permission tier: sandbox" in _words(shown)

    def test_setup_without_a_permissions_file_starts_with_guided(self) -> None:
        _run("setup")

        assert _tier_of_next_session() == "guided"

    def test_switching_provider_for_a_missing_key_keeps_the_tier(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_rules("sandbox")
        answers = iter(["2", "test-gemini-key"])
        monkeypatch.setattr("hachi.cli.first_run.Prompt.ask", lambda *_a, **_k: next(answers))
        # The menu has one more entry on a computer with Ollama.
        found = {**OnboardingService().detect_environment(), "ollama_cli": False}
        monkeypatch.setattr(OnboardingService, "detect_environment", lambda _self: found)

        assert _interactive_first_run_setup("ANTHROPIC_API_KEY", "anthropic")

        assert _tier_of_next_session() == "sandbox"

    def test_an_environment_tier_that_wins_over_a_choice_is_explained(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_rules("sandbox")
        monkeypatch.setenv("HACHI_PERMISSION_TIER", "sandbox")

        by_config_set = _words(_run("config-set", "safety_tier", "guided"))
        by_permissions = _words(_run("permissions", "--tier", "guided"))

        for shown in (by_config_set, by_permissions):
            assert "HACHI_PERMISSION_TIER says sandbox" in shown
            assert "Unset HACHI_PERMISSION_TIER" in shown

    def test_an_open_session_changes_with_the_settings_page(self) -> None:
        _write_rules("guided")
        runtime = _BootedRuntime()
        session_id = runtime.open()
        runtime.say(session_id, "My cat is called Miso.")

        runtime.update_permissions({"permissions": {"tier": "unrestricted"}})
        runtime.update_permissions({"permissions": {"tier": "sandbox"}})

        try:
            assert runtime.tier_of(session_id) == "sandbox"
            assert "My cat is called Miso." in runtime.remembered_by(session_id)
        finally:
            runtime.shutdown()

    def test_a_tier_that_cannot_be_saved_is_an_error(self) -> None:
        _write_rules("guided")
        # A folder in place of the lock file makes the save fail.
        get_hachi_paths().config_dir.joinpath("device-permissions.og.lock").mkdir()

        response = _gateway().put("/config/permissions", json={"permissions": {"tier": "sandbox"}})

        assert response.status_code >= 400
        assert "can't be saved" in response.text


class _BootedRuntime(_InProcessGatewayRuntime):
    """The real runtime, with a session that is already open."""

    def open(self) -> str:
        request = ConnectRequest(client_id="test", surface="web", protocol_version="1.0")
        self.register_connection("open-session", request)
        return "open-session"

    def say(self, session_id: str, text: str) -> None:
        self._get_agent(session_id).memory.add_message(Message(role="user", content=text))

    def remembered_by(self, session_id: str) -> str:
        return str(self._get_agent(session_id).memory.history)

    def tier_of(self, session_id: str) -> str:
        agent: AgentSession = self._get_agent(session_id)
        return str(agent.permission_gate.tier)
