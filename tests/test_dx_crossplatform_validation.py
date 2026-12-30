"""Regression tests for Batch C DX, cross-platform, and validation fixes."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from hachi.cli.first_run import _pre_flight_check
from hachi.cli.gateway_server import _gateway_readiness_probe
from hachi.cli.wizard._menu import SelectOption, select_option
from hachi.core.agent import ToolRegistry
from hachi.core.config._onboarding import OnboardingService
from hachi.core.llm import ToolCall
from hachi.core.obs.logging_setup import HachiJsonFormatter, setup_logging
from hachi.daemon import (
    DaemonConfig,
    DaemonInstaller,
    _build_windows_task_xml,
    build_launchd_plist,
    build_systemd_unit,
)
from hachi.gateway.routes.system import _service_descriptor


class TestToolInputSchemaValidation:
    def _registry(self) -> ToolRegistry:
        reg = ToolRegistry()
        reg.register(
            {
                "name": "create_item",
                "description": "Create an item.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "priority": {"type": "integer", "minimum": 1, "maximum": 5},
                        "mode": {"type": "string", "enum": ["fast", "safe"]},
                        "dry_run": {"type": "boolean"},
                    },
                    "required": ["title"],
                },
            },
            lambda **kwargs: f"ok:{kwargs}",
        )
        return reg

    def test_rejects_missing_required_argument(self) -> None:
        reg = self._registry()
        with pytest.raises(ValueError, match="missing required"):
            reg.execute(ToolCall(id="c1", name="create_item", input={}))

    def test_rejects_wrong_primitive_type_and_bool_as_int(self) -> None:
        reg = self._registry()
        with pytest.raises(ValueError, match="priority"):
            reg.execute(
                ToolCall(id="c1", name="create_item", input={"title": "x", "priority": True})
            )
        with pytest.raises(ValueError, match="title"):
            reg.execute(ToolCall(id="c2", name="create_item", input={"title": 123}))

    def test_rejects_out_of_range_number(self) -> None:
        reg = self._registry()
        with pytest.raises(ValueError, match="priority"):
            reg.execute(ToolCall(id="c1", name="create_item", input={"title": "x", "priority": 0}))
        with pytest.raises(ValueError, match="priority"):
            reg.execute(ToolCall(id="c2", name="create_item", input={"title": "x", "priority": 9}))

    def test_allows_valid_arguments(self) -> None:
        reg = self._registry()
        out = reg.execute(
            ToolCall(
                id="c1",
                name="create_item",
                input={"title": "ship", "priority": 3, "mode": "safe", "dry_run": False},
            )
        )
        assert out.startswith("ok:")


class TestKeylessCustomEndpointOnboarding:
    def test_validate_provider_allows_keyless_custom_base_url(self) -> None:
        service = OnboardingService()
        ok, msg = service.validate_provider(
            kind="openai-compatible",
            api_key_env=None,
            base_url="http://127.0.0.1:1234/v1",
        )
        assert ok is True
        assert "no api key" in msg.lower()

    def test_pre_flight_check_accepts_keyless_custom_endpoint(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        fake_cfg = MagicMock()
        fake_cfg.provider.kind = "openai-compatible"
        fake_cfg.provider.api_key_env = None
        fake_cfg.provider.base_url = "http://127.0.0.1:1234/v1"
        with patch("hachi.cli.first_run.load_effective_config", return_value=fake_cfg):
            assert _pre_flight_check() is True

    def test_gateway_readiness_probe_accepts_keyless_custom_endpoint(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        fake_paths = MagicMock()
        fake_paths.global_config_toml = tmp_path / "settings.toml"
        fake_paths.permissions_file = tmp_path / "device-permissions.og"
        fake_paths.sessions_db = tmp_path / "sessions.db"
        fake_paths.global_config_toml.write_text("", encoding="utf-8")
        fake_paths.permissions_file.write_text("", encoding="utf-8")

        fake_cfg = MagicMock()
        fake_cfg.provider.kind = "openai-compatible"
        fake_cfg.provider.api_key_env = None
        fake_cfg.provider.base_url = "http://127.0.0.1:1234/v1"

        with (
            patch("hachi.cli.gateway_server.get_hachi_paths", return_value=fake_paths),
            patch("hachi.cli.gateway_server.load_usable_config", return_value=fake_cfg),
        ):
            _ready, blockers, checks = _gateway_readiness_probe()

        assert "provider_configured" not in blockers
        assert "keyless" in checks["provider_configured"]

    def test_arrow_select_falls_back_when_raw_mode_unavailable(self) -> None:
        from rich.console import Console

        @contextmanager
        def _failed_mode(_fd: int):
            yield False

        options = [SelectOption(value="one", label="One"), SelectOption(value="two", label="Two")]
        console = Console(record=True)
        with (
            patch("hachi.cli.wizard._menu.sys.platform", "linux"),
            patch("hachi.cli.wizard._menu._supports_arrow_nav", return_value=True),
            patch("hachi.cli.wizard._menu._stdin_fd", return_value=0),
            patch("hachi.cli.wizard._menu._menu_mode", _failed_mode),
            patch("hachi.cli.wizard._menu.Prompt.ask", return_value="2") as prompt_ask,
        ):
            chosen = select_option(console, "Pick one", options, default_index=0)

        assert chosen == "two"
        prompt_ask.assert_called_once()


class TestCrossPlatformDaemonGeneration:
    def test_windows_task_xml_wraps_redirection_with_cmd_and_matches_utf16(
        self, tmp_path: Path
    ) -> None:
        log = tmp_path / "my logs" / "gateway.log"
        xml = _build_windows_task_xml(
            ["C:\\Program Files\\Hachi\\hachi.exe", "gateway"],
            "Hachi Gateway",
            log,
        )
        root = ET.fromstring(xml)
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        command_el = root.find(".//t:Exec/t:Command", ns)
        args_el = root.find(".//t:Exec/t:Arguments", ns)
        assert command_el is not None and command_el.text == "cmd.exe"
        expected = f'/s /c ""C:\\Program Files\\Hachi\\hachi.exe" gateway >> "{log}" 2>&1"'
        assert args_el is not None and args_el.text == expected
        interval_el = root.find(".//t:RestartOnFailure/t:Interval", ns)
        assert interval_el is not None and interval_el.text == "PT1M"

    def test_install_windows_writes_utf16_matching_xml_declaration(self, tmp_path: Path) -> None:
        captured: dict[str, bytes] = {}

        def fake_runner(cmd: list[str], **_kwargs: Any) -> Any:
            if "/xml" in cmd:
                captured["raw"] = Path(cmd[cmd.index("/xml") + 1]).read_bytes()
            return MagicMock(returncode=0)

        cfg = DaemonConfig(log_path=tmp_path / "gw.log")
        installer = DaemonInstaller(config=cfg, runner=fake_runner)
        installer._install_windows()

        decoded = captured["raw"].decode("utf-16")
        assert 'encoding="UTF-16"' in decoded

    def test_launchd_plist_escapes_xml_special_characters(self, tmp_path: Path) -> None:
        log = tmp_path / "a&b<log>.txt"
        plist = build_launchd_plist(["/opt/a&b/hachi", "gateway"], log)
        parsed = ET.fromstring(plist)
        assert parsed.tag == "plist"

    def test_systemd_unit_quotes_paths_with_spaces(self) -> None:
        unit = build_systemd_unit(["/opt/my app/hachi", "gateway", "--port", "8787"])
        assert "ExecStart='/opt/my app/hachi' gateway --port 8787" in unit


class TestDiagnosticsAndLogging:
    def test_service_descriptor_reports_real_package_version(self) -> None:
        from importlib.metadata import version

        descriptor = _service_descriptor()
        assert descriptor["version"] == version("hachi-og")
        assert descriptor["version"] != "1.0.0"

    def test_setup_logging_applies_json_formatter_to_existing_handlers(self) -> None:
        root = logging.getLogger()
        orig_handlers = list(root.handlers)
        orig_filters = list(root.filters)
        orig_level = root.level
        existing_handler = logging.StreamHandler()
        existing_handler.setFormatter(logging.Formatter("%(message)s"))
        try:
            root.handlers[:] = [existing_handler]
            setup_logging(log_format="json", level=logging.INFO)
            assert isinstance(existing_handler.formatter, HachiJsonFormatter)
        finally:
            root.handlers[:] = orig_handlers
            root.filters[:] = orig_filters
            root.setLevel(orig_level)
