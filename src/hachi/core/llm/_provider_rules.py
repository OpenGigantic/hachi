"""What some providers want in a request, besides the format that all of them share.

The rules come from OpenAI's and DeepSeek's documentation, read on 2026-12-23. A test
holds each of them, because a request that breaks one gets error 400 (BB-478).
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from hachi.core.config import DEFAULT_MODEL, default_model_for

_OPENAI_HOST = "api.openai.com"
_DEEPSEEK_HOST = "api.deepseek.com"
_GPT_VERSION = re.compile(r"gpt-(\d+)(?:\.(\d+))?")
# From this version on, chat completions refuse tools unless reasoning is off.
_FIRST_WITHOUT_REASONING = (5, 4)


# Providers that serve no Claude model. There, a Claude name is only the general default.
_WITHOUT_CLAUDE = frozenset({"chatgpt-web", "gemini"})


def choose_model(kind: str, model: str | None) -> str:
    """Return the model to ask a provider of *kind* for, given the one in its settings."""
    if model and not (kind in _WITHOUT_CLAUDE and model.startswith("claude-")):
        return model
    return default_model_for(kind) or DEFAULT_MODEL


def follow_provider_rules(payload: dict[str, Any], base_url: str) -> dict[str, Any]:
    """Return a chat request with the fields that the provider at *base_url* wants.

    Args:
        payload: The request in the shared format.
        base_url: The address that it goes to. An unknown one gets the request unchanged.
    """
    host = httpx.URL(base_url).host
    if host == _DEEPSEEK_HOST:
        # With thinking on, each later request has to repeat the model's thoughts.
        return {**payload, "thinking": {"type": "disabled"}}
    if host != _OPENAI_HOST and not host.endswith("." + _OPENAI_HOST):
        return payload
    request = {name: value for name, value in payload.items() if name != "max_tokens"}
    request["max_completion_tokens"] = payload["max_tokens"]
    if _gpt_version(payload["model"]) >= _FIRST_WITHOUT_REASONING:
        request["reasoning_effort"] = "none"
    return request


def advise_on_refusal(status_code: int, reason: str) -> str:
    """Return what to do about a request that the provider refused, or "" if Hachi can't tell.

    Args:
        status_code: The HTTP status of the answer.
        reason: What the provider said.
    """
    if status_code == httpx.codes.NOT_FOUND and "model" not in reason.lower():
        return (
            "Check provider.base_url in settings.toml. The address of most OpenAI-compatible "
            "servers ends in /v1."
        )
    if status_code == httpx.codes.NOT_FOUND:
        problem = "Providers remove old models."
    elif status_code == httpx.codes.BAD_REQUEST and "reasoning_effort" in reason:
        problem = "This model can't use tools in the way that Hachi calls it."
    else:
        return ""
    return (
        f"{problem} See the available ones with hachi models, and choose one with "
        "hachi config-set provider.model <name>."
    )


def _gpt_version(model: str) -> tuple[int, int]:
    match = _GPT_VERSION.match(model)
    return (int(match[1]), int(match[2] or 0)) if match else (0, 0)
