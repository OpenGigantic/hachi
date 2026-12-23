"""Bring the arguments that a model sends into the form that a tool expects."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping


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


def _allows_null(kind: Mapping[str, Any]) -> bool:
    choices = [*kind.get("anyOf", ()), *kind.get("oneOf", ())]
    if choices:
        return any(_allows_null(choice) for choice in choices)
    if "enum" in kind:
        return None in kind["enum"]
    return "type" not in kind or "null" in kind["type"]
