"""Bring the arguments that a model sends into the form that a tool expects."""

from __future__ import annotations

import inspect
import json
import re
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from hachi.core.agent._schema_validation import validate_tool_input

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

_ANY_NUMBER = {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}
_WHOLE_NUMBER = re.compile(r"[+-]?[0-9]{1,18}")
_NUMBER = re.compile(r"[+-]?[0-9]{1,18}(\.[0-9]{1,18})?")
_TRUTHS = {"true": True, "false": False}


def prepare_arguments(
    func: Callable[..., Any], sent: Mapping[str, Any], schema: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the arguments to call a tool with, or refuse what it can't take.

    Args:
        func: The tool's function.
        sent: What the model sent.
        schema: The definition of the tool.

    Raises:
        TypeError: If an argument is missing, or the tool doesn't have it.
        ValueError: If a value isn't what the definition asks for.
    """
    arguments = convert_texts(without_nulls(sent, schema), schema)
    check_arguments(func, arguments, schema)
    validate_tool_input(str(schema.get("name")), schema.get("input_schema"), arguments)
    return arguments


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


def convert_texts(arguments: Mapping[str, Any], schema: Mapping[str, Any]) -> dict[str, Any]:
    """Return *arguments* with a value for the text of one, and a text where the tool wants one.

    Some models send "1500" where a tool wants 1500, or an object where it wants a text (BB-769).
    What would lose something stays as it is, and so does a number for a text.

    Args:
        arguments: What the model sent.
        schema: The definition of the tool.
    """
    kinds = schema.get("input_schema", {}).get("properties", {})
    return {
        name: _convert(value, kinds.get(name, {}).get("type")) for name, value in arguments.items()
    }


def _convert(value: object, kind: str | list[str] | None) -> object:
    kinds = [kind] if isinstance(kind, str) else kind or []
    if "string" in kinds:
        return _as_text(value, kinds)
    return _as_value(value, kinds) if isinstance(value, str) else value


def _as_text(value: object, kinds: list[str]) -> object:
    """Return an object as its JSON, and a list of one text as that text."""
    if isinstance(value, dict) and "object" not in kinds:
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list) and "array" not in kinds and len(value) == 1:
        return value[0] if isinstance(value[0], str) else value
    return value


def _as_value(text: str, kinds: list[str]) -> object:
    if "boolean" in kinds and text.lower() in _TRUTHS:
        return _TRUTHS[text.lower()]
    if {"integer", "number"}.intersection(kinds) and _WHOLE_NUMBER.fullmatch(text):
        return int(text)
    if (
        "number" in kinds
        and _NUMBER.fullmatch(text)
        and Decimal(repr(float(text))) == Decimal(text)
    ):
        return float(text)
    return text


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
