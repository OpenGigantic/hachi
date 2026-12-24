"""Bring the arguments that a model sends into the form that a tool expects."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

_ANY_NUMBER = {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}


def without_nulls(arguments: Mapping[str, Any], schema: Mapping[str, Any]) -> dict[str, Any]:
    """Return *arguments* without each null that the tool has no use for.

    Some models send null for every argument that they leave out.

    Args:
        arguments: What the model sent.
        schema: The definition of the tool. A null stays if it allows one, or doesn't say.
    """
    kinds = schema.get("input_schema", {}).get("properties", {})
    return {
        name: value
        for name, value in arguments.items()
        if value is not None or _allows_null(kinds.get(name, {}))
    }


def check_arguments(
    func: Callable[..., Any], arguments: Mapping[str, Any], schema: Mapping[str, Any]
) -> None:
    """Refuse a call that *func* can't take, in words that help the model to correct it.

    Args:
        func: The tool's function.
        arguments: What the tool would be called with.
        schema: The definition of the tool, whose names the message lists.

    Raises:
        TypeError: If an argument is missing, or the tool doesn't have it.
    """
    signature = inspect.signature(func)
    try:
        signature.bind(**arguments)
    except TypeError:
        unknown = [name for name in arguments if name not in signature.parameters]
        missing = [
            name
            for name, parameter in signature.parameters.items()
            if name not in arguments
            and parameter.default is parameter.empty
            and parameter.kind not in _ANY_NUMBER
        ]
        mistake = "has no argument" if unknown else "needs the argument"
        names = [f"'{name}'" for name in unknown or missing]
        plural = "s" if len(names) > 1 else ""
        raise TypeError(
            f"{schema.get('name')} {mistake}{plural} {' and '.join(names)}. "
            f"It takes: {_list_arguments(schema)}."
        ) from None


def _list_arguments(schema: Mapping[str, Any]) -> str:
    definition = schema.get("input_schema", {})
    required = definition.get("required", ())
    names = definition.get("properties", {})
    return ", ".join(f"{name} (required)" if name in required else name for name in names) or "none"


def _allows_null(kind: Mapping[str, Any]) -> bool:
    choices = [*kind.get("anyOf", ()), *kind.get("oneOf", ())]
    if choices:
        return any(_allows_null(choice) for choice in choices)
    if "enum" in kind:
        return None in kind["enum"]
    return "type" not in kind or "null" in kind["type"]
