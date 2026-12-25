"""Resolve and invoke the turn-decision backend for model responses."""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from hachi.core.agent._model_response import ModelResponseAction, choose_model_response_action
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
    """Resolved turn-decision backend and its action chooser callable."""

    backend: TurnDecisionBackend
    choose_action: ModelResponseChooser


def default_turn_decision_runtime() -> TurnDecisionRuntime:
    """Return the built-in pure-Python turn-decision runtime."""
    return TurnDecisionRuntime(
        backend="python",
        choose_action=choose_model_response_action,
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

    _probe_native_chooser(native_choose)
    return TurnDecisionRuntime(
        backend="native",
        choose_action=_wrap_native_chooser(native_choose),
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
