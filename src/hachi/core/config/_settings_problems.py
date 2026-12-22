"""Finds misspelled keys and bad values in a parsed settings file.

A rejected value stays out of every message, because a header can hold a token.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import get_close_matches
from typing import TYPE_CHECKING, Any, get_args, get_origin

from pydantic import BaseModel, ValidationError

from hachi.core.config._cost_caps import InvalidCostCapError, parse_cost_cap
from hachi.core.config._settings import LimitsSettings, ResolvedConfig

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from pydantic_core import ErrorDetails

_COST_CAPS = tuple(name for name in LimitsSettings.model_fields if name.endswith("_cost_usd"))

# What to write instead, by the start of pydantic's error type.
_SUGGESTIONS = {
    "float": "Write a number without quotes, such as 1.5.",
    "int": "Write a whole number without quotes, such as 10.",
    "bool": "Write true or false, without quotes.",
    "string": "Write the text in quotes.",
    "list": 'Write a list, such as ["a", "b"].',
    "dict": "Write a section with its own keys, such as [provider].",
    "model": "Write a section with its own keys, such as [provider].",
}


@dataclass(frozen=True)
class SettingsProblem:
    """One mistake in the settings.

    Attributes:
        key: The dotted key, such as ``limits.max_turn_tokens``.
        reason: What is wrong with it.
        suggestion: What to write instead.
    """

    key: str
    reason: str
    suggestion: str = ""

    def __str__(self) -> str:
        return f"{self.key}: {self.reason}. {self.suggestion}".rstrip()


def find_unknown_keys(table: Mapping[str, Any]) -> list[SettingsProblem]:
    """Return the keys in *table* that Hachi doesn't know, at any depth.

    Names that the user makes up, such as those of providers, headers, and MCP servers,
    are never reported.
    """
    return list(_unknown_keys(table, ResolvedConfig, ()))


def find_bad_values(table: Mapping[str, Any]) -> list[SettingsProblem]:
    """Return the values in *table* that Hachi can't use."""
    try:
        ResolvedConfig.model_validate(table)
    except ValidationError as exc:
        return describe_validation_error(exc)
    limits = table.get("limits", {})
    problems = []
    for name in _COST_CAPS:
        if limits.get(name) is None:
            continue
        try:
            parse_cost_cap(limits[name], name)
        except InvalidCostCapError:
            reason = "The cap must be a finite number, 0 or more"
            problems.append(SettingsProblem(f"limits.{name}", reason, "Write 0 for no cap."))
    return problems


def describe_validation_error(exc: ValidationError) -> list[SettingsProblem]:
    """Return a problem for each value that the settings models rejected."""
    return [
        SettingsProblem(
            ".".join(str(part) for part in error["loc"]), error["msg"], _suggest_value(error)
        )
        for error in exc.errors(include_url=False)
    ]


def _suggest_value(error: ErrorDetails) -> str:
    """Suggest a choice that the rejected value resembles, or the kind of value to write."""
    if error["type"] == "literal_error":
        choices = re.findall(r"'([^']*)'", str(error.get("ctx", {}).get("expected", "")))
        close = get_close_matches(str(error["input"]).lower(), choices, n=1)
        return f'Did you mean "{close[0]}"?' if close else ""
    return _SUGGESTIONS.get(error["type"].split("_")[0], "")


def _unknown_keys(
    table: Mapping[str, Any], model: type[BaseModel], path: tuple[str, ...]
) -> Iterator[SettingsProblem]:
    for key, value in table.items():
        here = (*path, key)
        field = model.model_fields.get(key)
        if field is None:
            yield SettingsProblem(
                ".".join(here), "Hachi doesn't know this setting", _suggest_key(key, model, path)
            )
            continue
        nested, is_named = _nested_model(field.annotation)
        if nested is None or not isinstance(value, dict):
            continue
        if not is_named:
            yield from _unknown_keys(value, nested, here)
            continue
        for name, entry in value.items():
            if isinstance(entry, dict):
                yield from _unknown_keys(entry, nested, (*here, name))


def _suggest_key(key: str, model: type[BaseModel], path: tuple[str, ...]) -> str:
    """Suggest a key from the same section, or the same key in another one."""
    elsewhere = {full.rpartition(".")[2]: full for full in _known_keys(ResolvedConfig, ())}
    close = get_close_matches(key, model.model_fields, n=1)
    if key in elsewhere:
        meant = elsewhere[key]
    elif close:
        meant = ".".join((*path, close[0]))
    else:
        near = get_close_matches(key, elsewhere, n=1, cutoff=0.8)
        if not near:
            return "Remove it, or look it up in settings.example.toml."
        meant = elsewhere[near[0]]
    return f"Did you mean {meant}?"


def _known_keys(model: type[BaseModel], path: tuple[str, ...]) -> Iterator[str]:
    """Return the dotted name of every setting whose section has a fixed name."""
    for name, field in model.model_fields.items():
        nested, is_named = _nested_model(field.annotation)
        if nested is None:
            yield ".".join((*path, name))
        elif not is_named:
            yield from _known_keys(nested, (*path, name))


def _nested_model(annotation: object) -> tuple[type[BaseModel] | None, bool]:
    """Return the model behind a field, and whether the user names its entries.

    ``Section`` and ``Section | None`` are plain sections. ``dict[str, Section]`` is a
    table whose keys are names that the user chose.
    """
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation, False
    for argument in get_args(annotation):
        if isinstance(argument, type) and issubclass(argument, BaseModel):
            return argument, get_origin(annotation) is dict
    return None, False
