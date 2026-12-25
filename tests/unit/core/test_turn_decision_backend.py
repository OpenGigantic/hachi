"""Unit tests for the opt-in turn-decision backend resolver."""

from __future__ import annotations

from collections.abc import Callable
from types import ModuleType

import pytest

from hachi.core.agent import (
    ModelResponseAction,
    default_turn_decision_runtime,
    describe_turn_decision_backend,
    resolve_turn_decision_runtime,
)
from hachi.core.config import RuntimeSettings
from hachi.core.errors import ConfigError, TurnDecisionError


def _make_fake_native_module(choose: object) -> ModuleType:
    """Create a fake hachi_native module exposing choose_model_response_action."""
    module = ModuleType("hachi_native")
    module.choose_model_response_action = choose  # type: ignore[attr-defined]
    return module


def _valid_native_choose(
    *,
    has_text: bool,
    has_tool_calls: bool,
    stop_reason: str | None,
) -> str:
    """Mimic a valid hachi_native.choose_model_response_action implementation."""
    if has_tool_calls:
        return "dispatch_tools"
    if not has_text:
        return "finish_empty"
    if stop_reason in {"max_tokens", "length"}:
        return "finish_truncated"
    return "finish"


def _forbid_import(name: str) -> ModuleType:
    raise AssertionError(f"unexpected import of {name}")


def test_default_and_python_runtime_do_not_import_native() -> None:
    """Default and explicit python runtimes stay pure Python without importing native."""
    default_rt = default_turn_decision_runtime()
    resolved_rt = resolve_turn_decision_runtime("  PYTHON  ", import_module=_forbid_import)

    assert default_rt.backend == "python"
    assert resolved_rt.backend == "python"
    assert (
        resolved_rt.choose_action(has_text=True, has_tool_calls=False, stop_reason="end_turn")
        is ModelResponseAction.FINISH
    )


def test_native_resolution_maps_all_four_actions_to_exact_enum_singletons() -> None:
    """Valid native module resolves and returns exact ModelResponseAction singletons."""
    imported: list[str] = []

    def fake_import(name: str) -> ModuleType:
        imported.append(name)
        return _make_fake_native_module(_valid_native_choose)

    runtime = resolve_turn_decision_runtime("native", import_module=fake_import)

    assert imported == ["hachi_native"]
    assert runtime.backend == "native"
    cases = [
        (False, True, None, ModelResponseAction.DISPATCH_TOOLS),
        (False, False, None, ModelResponseAction.FINISH_EMPTY),
        (True, False, "max_tokens", ModelResponseAction.FINISH_TRUNCATED),
        (True, False, "end_turn", ModelResponseAction.FINISH),
    ]
    for has_text, has_tool_calls, stop_reason, expected in cases:
        result = runtime.choose_action(
            has_text=has_text,
            has_tool_calls=has_tool_calls,
            stop_reason=stop_reason,
        )
        assert result is expected


def test_missing_native_module_raises_unavailable_config_error() -> None:
    """ImportError from hachi_native raises ConfigError with opt-off guidance."""

    def missing_import(name: str) -> ModuleType:
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)

    with pytest.raises(ConfigError) as exc_info:
        resolve_turn_decision_runtime("native", import_module=missing_import)

    err = exc_info.value
    assert err.code == "config.native_backend_unavailable"
    assert err.http_status == 503
    assert "hachi-og-native" in err.detail
    assert "HACHI_TURN_DECISION_BACKEND=python" in err.detail
    assert '[runtime] turn_decision_backend = "python"' in err.detail


@pytest.mark.parametrize(
    "module_factory",
    [
        lambda: ModuleType("hachi_native"),
        lambda: _make_fake_native_module("not-a-callable"),
        lambda: _make_fake_native_module(lambda only_one_arg: "finish"),
        lambda: _make_fake_native_module(lambda *, has_text, has_tool_calls, stop_reason: "finish"),
        lambda: _make_fake_native_module(lambda *, has_text, has_tool_calls, stop_reason: 42),
        lambda: _make_fake_native_module(
            lambda *, has_text, has_tool_calls, stop_reason: (_ for _ in ()).throw(
                RuntimeError("probe boom")
            )
        ),
    ],
    ids=[
        "missing_attribute",
        "non_callable",
        "wrong_signature",
        "wrong_probe_value",
        "wrong_probe_type",
        "raising_probe",
    ],
)
def test_incompatible_native_module_raises_config_error(
    module_factory: Callable[[], ModuleType],
) -> None:
    """Missing callable or failed probe raises ConfigError with incompatible code."""

    def fake_import(_name: str) -> ModuleType:
        return module_factory()

    with pytest.raises(ConfigError) as exc_info:
        resolve_turn_decision_runtime("native", import_module=fake_import)

    err = exc_info.value
    assert err.code == "config.native_backend_incompatible"
    assert err.http_status == 500
    assert "HACHI_TURN_DECISION_BACKEND=python" in err.detail
    assert '[runtime] turn_decision_backend = "python"' in err.detail


def test_unknown_backend_name_raises_invalid_config_error() -> None:
    """Unknown backend name raises ConfigError naming valid options."""
    with pytest.raises(ConfigError) as exc_info:
        resolve_turn_decision_runtime("rust", import_module=_forbid_import)

    err = exc_info.value
    assert err.code == "config.invalid_turn_decision_backend"
    assert err.http_status == 400
    assert "python" in err.detail
    assert "native" in err.detail
    assert "HACHI_TURN_DECISION_BACKEND=python" in err.detail


def test_native_mid_turn_exception_raises_turn_decision_error_without_fallback() -> None:
    """Exceptions after startup validation raise TurnDecisionError without Python fallback."""
    calls = 0

    def flaky_native(*, has_text: bool, has_tool_calls: bool, stop_reason: str | None) -> str:
        nonlocal calls
        calls += 1
        if calls > 7:
            raise RuntimeError("native panic")
        return _valid_native_choose(
            has_text=has_text,
            has_tool_calls=has_tool_calls,
            stop_reason=stop_reason,
        )

    runtime = resolve_turn_decision_runtime(
        "native",
        import_module=lambda _name: _make_fake_native_module(flaky_native),
    )

    with pytest.raises(TurnDecisionError) as exc_info:
        runtime.choose_action(has_text=True, has_tool_calls=False, stop_reason="end_turn")

    err = exc_info.value
    assert err.code == "runtime.turn_decision_failed"
    assert err.http_status == 500
    assert err.context["backend"] == "native"
    assert calls == 8


def test_native_invalid_return_raises_turn_decision_error() -> None:
    """Unknown action string returned during a turn raises TurnDecisionError."""
    calls = 0

    def bad_return_native(
        *, has_text: bool, has_tool_calls: bool, stop_reason: str | None
    ) -> object:
        nonlocal calls
        calls += 1
        if calls > 7:
            return "unknown_action"
        return _valid_native_choose(
            has_text=has_text,
            has_tool_calls=has_tool_calls,
            stop_reason=stop_reason,
        )

    runtime = resolve_turn_decision_runtime(
        "native",
        import_module=lambda _name: _make_fake_native_module(bad_return_native),
    )

    with pytest.raises(TurnDecisionError) as exc_info:
        runtime.choose_action(has_text=True, has_tool_calls=False, stop_reason="end_turn")

    err = exc_info.value
    assert err.code == "runtime.turn_decision_failed"
    assert err.http_status == 500
    assert err.context["backend"] == "native"


def test_describe_turn_decision_backend_reports_all_states() -> None:
    """describe_turn_decision_backend reports python, native, and error states without raising."""
    assert describe_turn_decision_backend(None, import_module=_forbid_import) == "python"
    assert (
        describe_turn_decision_backend(
            RuntimeSettings(turn_decision_backend="python"),
            import_module=_forbid_import,
        )
        == "python"
    )

    native_settings = RuntimeSettings(turn_decision_backend="native")
    assert (
        describe_turn_decision_backend(
            native_settings,
            import_module=lambda _name: _make_fake_native_module(_valid_native_choose),
        )
        == "native"
    )

    def missing_import(name: str) -> ModuleType:
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)

    unavailable = describe_turn_decision_backend(native_settings, import_module=missing_import)
    assert unavailable.startswith("native (unavailable: ")
    assert "hachi-og-native" in unavailable

    incompatible = describe_turn_decision_backend(
        native_settings,
        import_module=lambda _name: ModuleType("hachi_native"),
    )
    assert incompatible.startswith("native (incompatible: ")

    invalid_settings = RuntimeSettings(turn_decision_backend="bogus")
    invalid = describe_turn_decision_backend(invalid_settings, import_module=_forbid_import)
    assert invalid.startswith("bogus (invalid: ")


def test_runtime_settings_normalize_backend_case_and_whitespace() -> None:
    """Normalize case and whitespace for both config files and environment values."""
    assert RuntimeSettings(turn_decision_backend=" NATIVE ").turn_decision_backend == "native"
    assert RuntimeSettings(turn_decision_backend=" Python ").turn_decision_backend == "python"


@pytest.mark.parametrize(
    "broken_import",
    [
        lambda name: (_ for _ in ()).throw(ImportError(f"cannot load {name}")),
        lambda name: (_ for _ in ()).throw(OSError("dynamic loader failure")),
    ],
)
def test_broken_extension_load_raises_incompatible_config_error(
    broken_import: Callable[[str], ModuleType],
) -> None:
    """A present but unloadable extension is incompatible, not reported as missing."""
    with pytest.raises(ConfigError) as exc_info:
        resolve_turn_decision_runtime("native", import_module=broken_import)

    err = exc_info.value
    assert err.code == "config.native_backend_incompatible"
    assert err.http_status == 500
    assert "HACHI_TURN_DECISION_BACKEND=python" in err.detail
    native_settings = RuntimeSettings(turn_decision_backend="native")
    status = describe_turn_decision_backend(native_settings, import_module=broken_import)
    assert status.startswith("native (incompatible: ")


def test_probe_rejects_native_that_ignores_the_length_reason() -> None:
    """The admission probe covers the length stop reason and branch order."""

    def incomplete_native(
        *, has_text: bool, has_tool_calls: bool, stop_reason: str | None
    ) -> str:
        if has_tool_calls:
            return "dispatch_tools"
        if not has_text:
            return "finish_empty"
        if stop_reason == "max_tokens":
            return "finish_truncated"
        return "finish"

    with pytest.raises(ConfigError) as exc_info:
        resolve_turn_decision_runtime(
            "native",
            import_module=lambda _name: _make_fake_native_module(incomplete_native),
        )

    assert exc_info.value.code == "config.native_backend_incompatible"
