"""Unit tests for the opt-in turn-decision backend resolver."""

from __future__ import annotations

from collections.abc import Callable
from types import ModuleType

import pytest

from hachi.core.agent import (
    InterruptAction,
    IterationAction,
    ModelResponseAction,
    PostModelBudgetAction,
    PreModelBudgetAction,
    PythonTurnBoundaries,
    TurnBoundaryLimits,
    default_turn_decision_runtime,
    describe_turn_decision_backend,
    resolve_turn_decision_runtime,
)
from hachi.core.config import RuntimeSettings
from hachi.core.errors import ConfigError, TurnDecisionError


class _ValidNativeBoundaryState:
    """Mimic hachi_native.TurnBoundaryState returning canonical action strings."""

    def __init__(
        self,
        *,
        max_iterations: int,
        max_tokens: int = 0,
        max_cost_usd: float = 0.0,
        token_safety_ceiling: int = 2_000_000,
        max_tokens_per_turn: int = 0,
        max_cost_per_turn: float = 0.0,
        turn_tokens_start: int = 0,
        turn_cost_start: float = 0.0,
        wall_deadline: float | None = None,
    ) -> None:
        self._inner = PythonTurnBoundaries(
            TurnBoundaryLimits(
                max_iterations=max_iterations,
                max_tokens=max_tokens,
                max_cost_usd=max_cost_usd,
                token_safety_ceiling=token_safety_ceiling,
                max_tokens_per_turn=max_tokens_per_turn,
                max_cost_per_turn=max_cost_per_turn,
                turn_tokens_start=turn_tokens_start,
                turn_cost_start=turn_cost_start,
                wall_deadline=wall_deadline,
            )
        )

    @property
    def iterations(self) -> int:
        return self._inner.iterations

    def begin_iteration(self) -> str:
        return self._inner.begin_iteration().value

    def check_interrupt(self, *, cancelled: bool, now_monotonic: float) -> str:
        return self._inner.check_interrupt(cancelled=cancelled, now_monotonic=now_monotonic).value

    def check_pre_model_budget(
        self,
        *,
        has_cost_tracker: bool,
        total_tokens: int,
        cache_read_tokens: int,
        estimated_cost_usd: float,
        next_call_max_tokens: int,
    ) -> str:
        return self._inner.check_pre_model_budget(
            has_cost_tracker=has_cost_tracker,
            total_tokens=total_tokens,
            cache_read_tokens=cache_read_tokens,
            estimated_cost_usd=estimated_cost_usd,
            next_call_max_tokens=next_call_max_tokens,
        ).value

    def check_post_model_budget(
        self,
        *,
        has_cost_tracker: bool,
        total_tokens: int,
        estimated_cost_usd: float,
    ) -> str:
        return self._inner.check_post_model_budget(
            has_cost_tracker=has_cost_tracker,
            total_tokens=total_tokens,
            estimated_cost_usd=estimated_cost_usd,
        ).value


def _make_fake_native_module(
    choose: object,
    boundaries: object = _ValidNativeBoundaryState,
) -> ModuleType:
    """Create a fake hachi_native module exposing decision callables."""
    module = ModuleType("hachi_native")
    module.choose_model_response_action = choose  # type: ignore[attr-defined]
    if boundaries is not None:
        module.TurnBoundaryState = boundaries  # type: ignore[attr-defined]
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

    def incomplete_native(*, has_text: bool, has_tool_calls: bool, stop_reason: str | None) -> str:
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


def test_probe_rejects_missing_or_broken_turn_boundary_state() -> None:
    """A native module missing or misimplementing TurnBoundaryState is incompatible."""
    missing = _make_fake_native_module(_valid_native_choose, boundaries=None)
    with pytest.raises(ConfigError) as exc_missing:
        resolve_turn_decision_runtime("native", import_module=lambda _name: missing)
    assert exc_missing.value.code == "config.native_backend_incompatible"

    class _BadCeilingBoundary(_ValidNativeBoundaryState):
        def check_pre_model_budget(
            self,
            *,
            has_cost_tracker: bool,
            total_tokens: int,
            cache_read_tokens: int,
            estimated_cost_usd: float,
            next_call_max_tokens: int,
        ) -> str:
            # Regression: forgets to exclude cache_read_tokens (BB-116).
            return super().check_pre_model_budget(
                has_cost_tracker=has_cost_tracker,
                total_tokens=total_tokens,
                cache_read_tokens=0,
                estimated_cost_usd=estimated_cost_usd,
                next_call_max_tokens=next_call_max_tokens,
            )

    broken = _make_fake_native_module(_valid_native_choose, boundaries=_BadCeilingBoundary)
    with pytest.raises(ConfigError) as exc_broken:
        resolve_turn_decision_runtime("native", import_module=lambda _name: broken)
    assert exc_broken.value.code == "config.native_backend_incompatible"

    class _BadInterruptPrecedence(_ValidNativeBoundaryState):
        def check_interrupt(self, *, cancelled: bool, now_monotonic: float) -> str:
            # Regression: checks deadline before cancellation.
            if self._inner._limits.wall_deadline is not None and (
                now_monotonic >= self._inner._limits.wall_deadline
            ):
                return InterruptAction.STOP_TIME_LIMIT.value
            return super().check_interrupt(cancelled=cancelled, now_monotonic=now_monotonic)

    bad_interrupt = _make_fake_native_module(
        _valid_native_choose, boundaries=_BadInterruptPrecedence
    )
    with pytest.raises(ConfigError) as exc_interrupt:
        resolve_turn_decision_runtime("native", import_module=lambda _name: bad_interrupt)
    assert exc_interrupt.value.code == "config.native_backend_incompatible"


def test_native_turn_boundaries_return_exact_enum_singletons_and_wrap_mid_turn_errors() -> None:
    """Validated native TurnBoundaryState maps actions and raises TurnDecisionError on faults."""
    runtime = resolve_turn_decision_runtime(
        "native",
        import_module=lambda _name: _make_fake_native_module(_valid_native_choose),
    )
    limits = TurnBoundaryLimits(
        max_iterations=1,
        max_tokens=100,
        max_tokens_per_turn=50,
        wall_deadline=50.0,
    )
    state = runtime.create_turn_boundaries(limits)
    assert state.begin_iteration() is IterationAction.CONTINUE
    assert state.iterations == 1
    assert state.begin_iteration() is IterationAction.STOP_ITERATION_LIMIT
    assert state.check_interrupt(cancelled=False, now_monotonic=49.0) is InterruptAction.CONTINUE
    assert (
        state.check_interrupt(cancelled=False, now_monotonic=50.0)
        is InterruptAction.STOP_TIME_LIMIT
    )
    assert (
        state.check_interrupt(cancelled=True, now_monotonic=99.0) is InterruptAction.STOP_CANCELLED
    )
    assert (
        state.check_pre_model_budget(
            has_cost_tracker=True,
            total_tokens=100,
            cache_read_tokens=0,
            estimated_cost_usd=0.0,
            next_call_max_tokens=0,
        )
        is PreModelBudgetAction.STOP_SESSION_TOKENS
    )
    assert (
        state.check_post_model_budget(
            has_cost_tracker=True,
            total_tokens=50,
            estimated_cost_usd=0.0,
        )
        is PostModelBudgetAction.STOP_TURN_TOKENS
    )

    fail_runtime = False

    class _FlakyBoundary(_ValidNativeBoundaryState):
        def begin_iteration(self) -> str:
            if fail_runtime:
                raise RuntimeError("boundary panic")
            return super().begin_iteration()

        def check_interrupt(self, *, cancelled: bool, now_monotonic: float) -> str:
            if fail_runtime:
                return "bogus_interrupt_action"
            return super().check_interrupt(cancelled=cancelled, now_monotonic=now_monotonic)

    flaky_rt = resolve_turn_decision_runtime(
        "native",
        import_module=lambda _name: _make_fake_native_module(
            _valid_native_choose, boundaries=_FlakyBoundary
        ),
    )
    fail_runtime = True
    flaky_state = flaky_rt.create_turn_boundaries(TurnBoundaryLimits(max_iterations=2))
    with pytest.raises(TurnDecisionError) as exc_info:
        flaky_state.begin_iteration()
    assert exc_info.value.code == "runtime.turn_decision_failed"
    with pytest.raises(TurnDecisionError) as exc_interrupt:
        flaky_state.check_interrupt(cancelled=False, now_monotonic=0.0)
    assert exc_interrupt.value.code == "runtime.turn_decision_failed"
