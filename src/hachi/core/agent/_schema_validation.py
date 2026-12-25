"""Pre-execution JSON Schema validation for registered tool calls (BB-348)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


_TYPE_CHECKS: dict[str, Callable[[object], bool]] = {
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": _is_int,
    "number": _is_number,
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def _matches_type(value: object, expected: str) -> bool:
    """Return True when *value* satisfies JSON Schema primitive type *expected*."""
    checker = _TYPE_CHECKS.get(expected)
    return True if checker is None else checker(value)


def _validate_type(tool_name: str, key: str, value: object, raw_type: object) -> None:
    if isinstance(raw_type, str):
        allowed_types = [raw_type]
    elif isinstance(raw_type, list):
        allowed_types = [t for t in raw_type if isinstance(t, str)]
    else:
        return
    if not allowed_types or any(_matches_type(value, expected) for expected in allowed_types):
        return
    expected_desc = " or ".join(allowed_types)
    raise ValueError(
        f"Tool call '{tool_name}' argument '{key}' must be {expected_desc}, "
        f"got {type(value).__name__}."
    )


def _validate_property(
    tool_name: str, key: str, value: object, prop_schema: Mapping[str, Any]
) -> None:
    if value is None:
        return
    _validate_type(tool_name, key, value, prop_schema.get("type"))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = prop_schema.get("minimum")
        if isinstance(minimum, (int, float)) and value < minimum:
            raise ValueError(
                f"Tool call '{tool_name}' argument '{key}' must be >= {minimum}, got {value}."
            )
        maximum = prop_schema.get("maximum")
        if isinstance(maximum, (int, float)) and value > maximum:
            raise ValueError(
                f"Tool call '{tool_name}' argument '{key}' must be <= {maximum}, got {value}."
            )


def validate_tool_input(
    tool_name: str,
    input_schema: Mapping[str, Any] | None,
    tool_input: Mapping[str, Any],
) -> None:
    """Validate *tool_input* against a tool's declared JSON Schema before execution."""
    if not isinstance(input_schema, Mapping):
        return
    required = input_schema.get("required")
    if isinstance(required, list):
        missing = [key for key in required if isinstance(key, str) and tool_input.get(key) is None]
        if missing:
            raise ValueError(
                f"Tool call '{tool_name}' missing required argument(s): {', '.join(missing)}."
            )
    properties = input_schema.get("properties")
    if not isinstance(properties, Mapping):
        return
    for key, value in tool_input.items():
        prop_schema = properties.get(key)
        if isinstance(prop_schema, Mapping):
            _validate_property(tool_name, key, value, prop_schema)
