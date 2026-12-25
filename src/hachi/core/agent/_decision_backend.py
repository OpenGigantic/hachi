"""Resolve and invoke the turn-decision backend for model responses."""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol, TypeVar

from hachi.core.agent._model_response import ModelResponseAction, choose_model_response_action
from hachi.core.agent._turn_boundaries import (
    InterruptAction,
    IterationAction,
    PostModelBudgetAction,
    PreModelBudgetAction,
    TurnBoundaries,
    TurnBoundariesFactory,
    TurnBoundaryLimits,
    create_python_turn_boundaries,
)
from hachi.core.errors import ConfigError, TurnDecisionError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from types import ModuleType

    from hachi.core.config import RuntimeSettings, TurnDecisionBackend

_OPT_OFF_GUIDANCE = (
    'Set HACHI_TURN_DECISION_BACKEND=python or [runtime] turn_decision_backend = "python" '
    "to use the built-in Python backend."
)

_ACTIONS_BY_VALUE: Mapping[str, ModelResponseAction] = MappingProxyType(
    {action.value: action for action in ModelResponseAction}
)
_ITERATION_ACTIONS_BY_VALUE: Mapping[str, IterationAction] = MappingProxyType(
    {action.value: action for action in IterationAction}
)
_INTERRUPT_ACTIONS_BY_VALUE: Mapping[str, InterruptAction] = MappingProxyType(
    {action.value: action for action in InterruptAction}
)
_PRE_BUDGET_ACTIONS_BY_VALUE: Mapping[str, PreModelBudgetAction] = MappingProxyType(
    {action.value: action for action in PreModelBudgetAction}
)
_POST_BUDGET_ACTIONS_BY_VALUE: Mapping[str, PostModelBudgetAction] = MappingProxyType(
    {action.value: action for action in PostModelBudgetAction}
)

_COMPATIBILITY_PROBES: tuple[tuple[bool, bool, str | None, str], ...] = (
    (False, True, None, ModelResponseAction.DISPATCH_TOOLS.value),
    (True, True, "max_tokens", ModelResponseAction.DISPATCH_TOOLS.value),
    (False, False, None, ModelResponseAction.FINISH_EMPTY.value),
    (False, False, "max_tokens", ModelResponseAction.FINISH_EMPTY.value),
    (True, False, "max_tokens", ModelResponseAction.FINISH_TRUNCATED.value),
    (True, False, "length", ModelResponseAction.FINISH_TRUNCATED.value),
    (True, False, "end_turn", ModelResponseAction.FINISH.value),
)


class ModelResponseChooser(Protocol):
    """Callable that selects the next execution-loop action after a model response."""

    def __call__(
        self,
        *,
        has_text: bool,
        has_tool_calls: bool,
        stop_reason: str | None,
    ) -> ModelResponseAction:
        """Choose the next turn action from normalized model-response flags."""
        ...


@dataclass(frozen=True, slots=True)
class TurnDecisionRuntime:
    """Resolved turn-decision backend, response chooser, and turn-boundary factory."""

    backend: TurnDecisionBackend
    choose_action: ModelResponseChooser
    create_turn_boundaries: TurnBoundariesFactory = create_python_turn_boundaries


def default_turn_decision_runtime() -> TurnDecisionRuntime:
    """Return the built-in pure-Python turn-decision runtime."""
    return TurnDecisionRuntime(
        backend="python",
        choose_action=choose_model_response_action,
        create_turn_boundaries=create_python_turn_boundaries,
    )


def _probe_native_chooser(native_choose: Callable[..., object]) -> None:
    """Verify the native chooser matches all four expected action values."""
    for has_text, has_tool_calls, stop_reason, expected in _COMPATIBILITY_PROBES:
        try:
            # Boundary call into the optional native extension during startup validation.
            result = native_choose(
                has_text=has_text,
                has_tool_calls=has_tool_calls,
                stop_reason=stop_reason,
            )
        except Exception as exc:
            raise ConfigError(
                "Native turn-decision backend failed its compatibility probe "
                f"({type(exc).__name__}: {exc}). {_OPT_OFF_GUIDANCE}",
                code="config.native_backend_incompatible",
                http_status=500,
                context={"backend": "native"},
            ) from exc
        if not isinstance(result, str) or result != expected:
            raise ConfigError(
                "Native turn-decision backend returned an incompatible probe result: "
                f"expected {expected!r}, got {result!r}. {_OPT_OFF_GUIDANCE}",
                code="config.native_backend_incompatible",
                http_status=500,
                context={"backend": "native", "expected": expected, "actual": repr(result)},
            )


def _wrap_native_chooser(native_choose: Callable[..., object]) -> ModelResponseChooser:
    """Wrap the validated native callable so it returns exact enum singletons."""

    def _choose_action(
        *,
        has_text: bool,
        has_tool_calls: bool,
        stop_reason: str | None,
    ) -> ModelResponseAction:
        try:
            # Boundary call into the optional native extension during a turn.
            raw = native_choose(
                has_text=has_text,
                has_tool_calls=has_tool_calls,
                stop_reason=stop_reason,
            )
        except Exception as exc:
            raise TurnDecisionError(
                f"Native turn-decision backend raised {type(exc).__name__}: {exc}",
                context={"backend": "native"},
            ) from exc

        action = _ACTIONS_BY_VALUE.get(raw) if isinstance(raw, str) else None
        if action is None:
            raise TurnDecisionError(
                f"Native turn-decision backend returned an unknown action: {raw!r}",
                context={"backend": "native", "returned": repr(raw)},
            )
        return action

    return _choose_action


def _incompatible_native_error(
    detail: str, context: dict[str, object] | None = None
) -> ConfigError:
    payload: dict[str, object] = {"backend": "native"}
    if context:
        payload.update(context)
    return ConfigError(
        f"{detail} {_OPT_OFF_GUIDANCE}",
        code="config.native_backend_incompatible",
        http_status=500,
        context=payload,
    )


_ActionT = TypeVar("_ActionT")


class _NativeBoundaryObject(Protocol):
    @property
    def iterations(self) -> object: ...

    def begin_iteration(self) -> object: ...

    def check_interrupt(self, *, cancelled: bool, now_monotonic: float) -> object: ...

    def check_pre_model_budget(
        self,
        *,
        has_cost_tracker: bool,
        total_tokens: int,
        cache_read_tokens: int,
        estimated_cost_usd: float,
        next_call_max_tokens: int,
    ) -> object: ...

    def check_post_model_budget(
        self,
        *,
        has_cost_tracker: bool,
        total_tokens: int,
        estimated_cost_usd: float,
    ) -> object: ...


def _probe_native_boundaries(native_cls: Callable[..., _NativeBoundaryObject]) -> None:
    """Verify the native TurnBoundaryState matches Python across all boundary actions."""
    try:
        state = native_cls(
            max_iterations=2,
            max_tokens=1_000,
            max_cost_usd=1.0,
            token_safety_ceiling=500,
            max_tokens_per_turn=500,
            max_cost_per_turn=0.25,
            turn_tokens_start=100,
            turn_cost_start=0.125,
            wall_deadline=100.0,
        )
        no_deadline_state = native_cls(max_iterations=1, wall_deadline=None)
        checks: list[tuple[object, object, str]] = [
            (state.iterations, 0, "initial iterations"),
            (state.begin_iteration(), IterationAction.CONTINUE.value, "iteration 1"),
            (state.iterations, 1, "iterations after 1"),
            (state.begin_iteration(), IterationAction.CONTINUE.value, "iteration 2"),
            (state.iterations, 2, "iterations after 2"),
            (
                state.begin_iteration(),
                IterationAction.STOP_ITERATION_LIMIT.value,
                "iteration limit",
            ),
            (
                state.check_interrupt(cancelled=False, now_monotonic=99.5),
                InterruptAction.CONTINUE.value,
                "interrupt before deadline",
            ),
            (
                state.check_interrupt(cancelled=False, now_monotonic=100.0),
                InterruptAction.STOP_TIME_LIMIT.value,
                "interrupt at deadline",
            ),
            (
                state.check_interrupt(cancelled=True, now_monotonic=150.0),
                InterruptAction.STOP_CANCELLED.value,
                "cancel overrides deadline",
            ),
            (
                no_deadline_state.check_interrupt(cancelled=False, now_monotonic=999_999.0),
                InterruptAction.CONTINUE.value,
                "interrupt without deadline",
            ),
            (
                state.check_pre_model_budget(
                    has_cost_tracker=False,
                    total_tokens=9_999,
                    cache_read_tokens=0,
                    estimated_cost_usd=99.0,
                    next_call_max_tokens=9_999,
                ),
                PreModelBudgetAction.CONTINUE.value,
                "pre-model no tracker",
            ),
            (
                state.check_pre_model_budget(
                    has_cost_tracker=True,
                    total_tokens=1_000,
                    cache_read_tokens=0,
                    estimated_cost_usd=5.0,
                    next_call_max_tokens=0,
                ),
                PreModelBudgetAction.STOP_SESSION_TOKENS.value,
                "session token cap",
            ),
            (
                state.check_pre_model_budget(
                    has_cost_tracker=True,
                    total_tokens=999,
                    cache_read_tokens=0,
                    estimated_cost_usd=1.0,
                    next_call_max_tokens=0,
                ),
                PreModelBudgetAction.STOP_SESSION_COST.value,
                "session cost cap",
            ),
            (
                state.check_pre_model_budget(
                    has_cost_tracker=True,
                    total_tokens=900,
                    cache_read_tokens=600,
                    estimated_cost_usd=0.2,
                    next_call_max_tokens=100,
                ),
                PreModelBudgetAction.CONTINUE.value,
                "cache-read exclusion",
            ),
            (
                state.check_pre_model_budget(
                    has_cost_tracker=True,
                    total_tokens=900,
                    cache_read_tokens=600,
                    estimated_cost_usd=0.2,
                    next_call_max_tokens=200,
                ),
                PreModelBudgetAction.STOP_SAFETY_CEILING.value,
                "safety ceiling",
            ),
            (
                state.check_post_model_budget(
                    has_cost_tracker=True,
                    total_tokens=599,
                    estimated_cost_usd=0.365,
                ),
                PostModelBudgetAction.CONTINUE.value,
                "post-model under limit",
            ),
            (
                state.check_post_model_budget(
                    has_cost_tracker=True,
                    total_tokens=600,
                    estimated_cost_usd=1.0,
                ),
                PostModelBudgetAction.STOP_TURN_TOKENS.value,
                "turn token cap",
            ),
            (
                state.check_post_model_budget(
                    has_cost_tracker=True,
                    total_tokens=599,
                    estimated_cost_usd=0.375,
                ),
                PostModelBudgetAction.CONFIRM_TURN_COST.value,
                "turn cost confirmation",
            ),
        ]
    except Exception as exc:
        raise _incompatible_native_error(
            "Native TurnBoundaryState failed its compatibility probe "
            f"({type(exc).__name__}: {exc})."
        ) from exc

    for actual, expected, label in checks:
        if type(actual) is not type(expected) or actual != expected:
            raise _incompatible_native_error(
                f"Native TurnBoundaryState returned an incompatible probe result for {label}: "
                f"expected {expected!r}, got {actual!r}.",
                context={"probe": label, "expected": repr(expected), "actual": repr(actual)},
            )


class _NativeTurnBoundaries:
    """Wrap one owned native TurnBoundaryState so errors raise TurnDecisionError."""

    def __init__(self, inner: _NativeBoundaryObject) -> None:
        self._inner = inner

    @property
    def iterations(self) -> int:
        try:
            raw = self._inner.iterations
        except Exception as exc:
            raise TurnDecisionError(
                f"Native TurnBoundaryState.iterations raised {type(exc).__name__}: {exc}",
                context={"backend": "native"},
            ) from exc
        if type(raw) is not int:
            raise TurnDecisionError(
                f"Native TurnBoundaryState.iterations returned a non-integer: {raw!r}",
                context={"backend": "native", "returned": repr(raw)},
            )
        return raw

    @staticmethod
    def _decode_action(
        method: str,
        raw: object,
        table: Mapping[str, _ActionT],
    ) -> _ActionT:
        action = table.get(raw) if isinstance(raw, str) else None
        if action is None:
            raise TurnDecisionError(
                f"Native TurnBoundaryState.{method} returned an unknown action: {raw!r}",
                context={"backend": "native", "returned": repr(raw)},
            )
        return action

    def _invoke(
        self, method: str, fn: Callable[[], object], table: Mapping[str, _ActionT]
    ) -> _ActionT:
        try:
            raw = fn()
        except Exception as exc:
            raise TurnDecisionError(
                f"Native TurnBoundaryState.{method} raised {type(exc).__name__}: {exc}",
                context={"backend": "native"},
            ) from exc
        return self._decode_action(method, raw, table)

    def begin_iteration(self) -> IterationAction:
        return self._invoke(
            "begin_iteration",
            self._inner.begin_iteration,
            _ITERATION_ACTIONS_BY_VALUE,
        )

    def check_interrupt(self, *, cancelled: bool, now_monotonic: float) -> InterruptAction:
        return self._invoke(
            "check_interrupt",
            lambda: self._inner.check_interrupt(cancelled=cancelled, now_monotonic=now_monotonic),
            _INTERRUPT_ACTIONS_BY_VALUE,
        )

    def check_pre_model_budget(
        self,
        *,
        has_cost_tracker: bool,
        total_tokens: int,
        cache_read_tokens: int,
        estimated_cost_usd: float,
        next_call_max_tokens: int,
    ) -> PreModelBudgetAction:
        return self._invoke(
            "check_pre_model_budget",
            lambda: self._inner.check_pre_model_budget(
                has_cost_tracker=has_cost_tracker,
                total_tokens=total_tokens,
                cache_read_tokens=cache_read_tokens,
                estimated_cost_usd=estimated_cost_usd,
                next_call_max_tokens=next_call_max_tokens,
            ),
            _PRE_BUDGET_ACTIONS_BY_VALUE,
        )

    def check_post_model_budget(
        self,
        *,
        has_cost_tracker: bool,
        total_tokens: int,
        estimated_cost_usd: float,
    ) -> PostModelBudgetAction:
        return self._invoke(
            "check_post_model_budget",
            lambda: self._inner.check_post_model_budget(
                has_cost_tracker=has_cost_tracker,
                total_tokens=total_tokens,
                estimated_cost_usd=estimated_cost_usd,
            ),
            _POST_BUDGET_ACTIONS_BY_VALUE,
        )


def _wrap_native_boundaries_factory(
    native_cls: Callable[..., _NativeBoundaryObject],
) -> TurnBoundariesFactory:
    """Wrap the validated native TurnBoundaryState constructor for per-turn ownership."""

    def _create(limits: TurnBoundaryLimits) -> TurnBoundaries:
        try:
            inner = native_cls(
                max_iterations=limits.max_iterations,
                max_tokens=limits.max_tokens,
                max_cost_usd=limits.max_cost_usd,
                token_safety_ceiling=limits.token_safety_ceiling,
                max_tokens_per_turn=limits.max_tokens_per_turn,
                max_cost_per_turn=limits.max_cost_per_turn,
                turn_tokens_start=limits.turn_tokens_start,
                turn_cost_start=limits.turn_cost_start,
                wall_deadline=limits.wall_deadline,
            )
        except Exception as exc:
            raise TurnDecisionError(
                f"Native TurnBoundaryState constructor raised {type(exc).__name__}: {exc}",
                context={"backend": "native"},
            ) from exc
        return _NativeTurnBoundaries(inner)

    return _create


def _load_native_module(
    import_module: Callable[[str], ModuleType],
) -> ModuleType:
    """Import hachi_native, separating a missing wheel from a broken extension."""
    try:
        return import_module("hachi_native")
    except ModuleNotFoundError as exc:
        if exc.name == "hachi_native":
            raise ConfigError(
                "Native turn-decision backend requested, but the optional hachi-og-native "
                f"wheel is not installed ({exc}). {_OPT_OFF_GUIDANCE}",
                code="config.native_backend_unavailable",
                http_status=503,
                context={"backend": "native"},
            ) from exc
        raise ConfigError(
            "Native turn-decision backend failed to load its extension: "
            f"{type(exc).__name__}: {exc}. {_OPT_OFF_GUIDANCE}",
            code="config.native_backend_incompatible",
            http_status=500,
            context={"backend": "native"},
        ) from exc
    except Exception as exc:
        raise ConfigError(
            "Native turn-decision backend failed to load its extension: "
            f"{type(exc).__name__}: {exc}. {_OPT_OFF_GUIDANCE}",
            code="config.native_backend_incompatible",
            http_status=500,
            context={"backend": "native"},
        ) from exc


def resolve_turn_decision_runtime(
    backend: str = "python",
    *,
    import_module: Callable[[str], ModuleType] = importlib.import_module,
) -> TurnDecisionRuntime:
    """Resolve and validate the requested turn-decision backend.

    Args:
        backend: Configured backend name (``"python"`` or ``"native"``).
        import_module: Module importer used when loading ``hachi_native``.

    Returns:
        A validated :class:`TurnDecisionRuntime`.

    Raises:
        ConfigError: If ``backend`` is invalid, ``hachi_native`` is not installed,
            or the native module fails compatibility checks.
    """
    normalized = backend.strip().lower()
    if normalized == "python":
        return default_turn_decision_runtime()
    if normalized != "native":
        raise ConfigError(
            f"Invalid turn-decision backend {backend!r}. "
            "Valid values are 'python' and 'native'. "
            "Select Python with HACHI_TURN_DECISION_BACKEND=python.",
            code="config.invalid_turn_decision_backend",
            http_status=400,
            context={"backend": backend},
        )

    native_module = _load_native_module(import_module)
    native_choose = getattr(native_module, "choose_model_response_action", None)
    if not callable(native_choose):
        raise ConfigError(
            "Native turn-decision module hachi_native does not expose a callable "
            f"choose_model_response_action attribute. {_OPT_OFF_GUIDANCE}",
            code="config.native_backend_incompatible",
            http_status=500,
            context={"backend": "native"},
        )

    native_boundaries = getattr(native_module, "TurnBoundaryState", None)
    if not callable(native_boundaries):
        raise _incompatible_native_error(
            "Native turn-decision module hachi_native does not expose a callable "
            "TurnBoundaryState attribute."
        )

    _probe_native_chooser(native_choose)
    _probe_native_boundaries(native_boundaries)
    return TurnDecisionRuntime(
        backend="native",
        choose_action=_wrap_native_chooser(native_choose),
        create_turn_boundaries=_wrap_native_boundaries_factory(native_boundaries),
    )


def describe_turn_decision_backend(
    runtime: RuntimeSettings | None = None,
    *,
    import_module: Callable[[str], ModuleType] = importlib.import_module,
) -> str:
    """Return a diagnostic status string for the configured turn-decision backend.

    Args:
        runtime: The resolved ``[runtime]`` settings, or ``None`` for defaults.
        import_module: Module importer forwarded when probing ``hachi_native``.

    Returns:
        ``"python"``, ``"native"``, or a status string explaining why the
        configured backend could not be activated. Never raises.
    """
    if runtime is None:
        return "python"

    requested = runtime.turn_decision_backend.strip()
    normalized = requested.lower()
    if normalized == "python":
        return "python"

    try:
        resolve_turn_decision_runtime(normalized, import_module=import_module)
    except ConfigError as exc:
        if exc.code == "config.native_backend_unavailable":
            return f"native (unavailable: {exc.detail})"
        if exc.code == "config.native_backend_incompatible":
            return f"native (incompatible: {exc.detail})"
        label = requested or normalized
        return f"{label} (invalid: {exc.detail})"
    return "native"
