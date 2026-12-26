"""BB-372: what Hachi says about each permission tier matches what the tier does."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.cli.wizard._guided import SAFETY_OPTIONS
from hachi.core.config import ResolvedConfig, get_hachi_paths, save_permission_tier

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")

_ROOT = Path(__file__).parents[2]
_TIERS = {"sandbox", "guided", "unrestricted"}
# Rich ignores COLUMNS if the output counts as a terminal and TERM is "dumb", as it can in CI.
_WIDE_OUTPUT = {"COLUMNS": "200", "TTY_COMPATIBLE": "0"}


def _panel() -> str:
    result = CliRunner().invoke(app, ["permissions"], env=_WIDE_OUTPUT)
    assert result.exit_code == 0, result.output
    return " ".join(re.sub("[│╭╮╰╯─]", " ", result.output).split())


def _add_to_rules(line: str, after: str) -> None:
    path = get_hachi_paths().permissions_file
    text = path.read_text(encoding="utf-8")
    assert after in text
    path.write_text(text.replace(after, line, 1), encoding="utf-8")


@pytest.mark.parametrize(
    ("tier", "mcp"), [("sandbox", "Disabled"), ("guided", "Enabled"), ("unrestricted", "Enabled")]
)
def test_the_permissions_command_shows_whether_mcp_tools_can_run(tier: str, mcp: str) -> None:
    save_permission_tier(tier)

    assert f"MCP Filesystem {mcp}" in _panel()


def test_the_permissions_command_says_that_a_sandbox_terminal_only_reads() -> None:
    save_permission_tier("sandbox")
    _add_to_rules("enabled=true\nallowed_commands=cat, rm", "enabled=false\nallowed_commands=")

    assert "Terminal Reading commands only" in _panel()


def _described_by_the_wizard() -> dict[str, str]:
    return {option.value: option.description for option in SAFETY_OPTIONS}


def _described_by_the_reset() -> dict[str, str]:
    result = CliRunner().invoke(app, ["permissions", "--reset"], input="1\n", env=_WIDE_OUTPUT)
    lines = {
        tier: line
        for line in result.output.splitlines()
        for tier in _TIERS
        if re.search(rf"\[\d\]\W+{tier}", line, re.IGNORECASE)
    }
    assert lines.keys() == _TIERS, result.output
    return lines


@pytest.mark.parametrize("describe", [_described_by_the_wizard, _described_by_the_reset])
def test_the_setup_choices_say_what_each_tier_does(describe: object) -> None:
    assert callable(describe)
    texts = describe()

    assert "read-only" in texts["sandbox"].lower()
    assert "asks" in texts["guided"].lower()
    assert "asks" not in texts["sandbox"].lower()
    assert "without asking" in texts["unrestricted"].lower()


def _tier_section_of_the_cookbook() -> str:
    text = (_ROOT / "docs" / "guides" / "cookbook.md").read_text(encoding="utf-8")
    return text.split("## Permissions & security tiers", 1)[1].split("\n## ", 1)[0]


def test_the_cookbook_describes_the_tiers_that_exist() -> None:
    section = _tier_section_of_the_cookbook()

    assert set(re.findall(r"^\| `(\w+)` \|", section, re.MULTILINE)) == _TIERS
    assert "no network" not in section


def test_the_cookbook_settings_example_is_valid() -> None:
    example = re.search(r"```toml\n(.*?)```", _tier_section_of_the_cookbook(), re.DOTALL)
    assert example is not None
    permissions = tomllib.loads(example[1])["permissions"]

    assert permissions["tier"] in _TIERS
    assert permissions.keys() <= ResolvedConfig().permissions.model_dump().keys()


@pytest.mark.parametrize("page", ["docs/guides/cookbook.md", "docs/guides/configuration.md"])
def test_the_guides_say_that_a_web_address_can_carry_data_out(page: str) -> None:
    assert "web address can carry" in (_ROOT / page).read_text(encoding="utf-8")
