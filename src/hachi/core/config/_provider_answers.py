"""How setup answers change the saved provider's address and key names."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hachi.core.config._settings import ProviderSettings


_OPENAI_URL = "https://api.openai.com/v1"


def apply_connection_answers(
    saved: ProviderSettings, answers: Mapping[str, object], *, kind_changed: bool
) -> None:
    """Set the address and key names that *answers* holds, where None clears one.

    An answer that is left out keeps the saved value, except after a change of server.
    A new provider doesn't keep the old address, and a new provider or address
    doesn't keep the old key or the old headers (BB-334, BB-335, BB-572).
    """
    old_url = saved.base_url
    if "base_url" in answers or kind_changed:
        saved.base_url = _text_or_none(answers.get("base_url"))
    moved = kind_changed or not is_same_address(saved.kind, old_url, saved.base_url)
    if "api_key_env" in answers or moved:
        saved.api_key_env = _text_or_none(answers.get("api_key_env"))
    if "api_key_ref" in answers or moved:
        saved.api_key_ref = _text_or_none(answers.get("api_key_ref"))
    if moved and "headers" not in answers:
        saved.headers = {}


def is_same_address(kind: str, one: object, other: object) -> bool:
    """Whether two base URLs name the same server, where None is the provider's own.

    The settings page asks for OpenAI's address, and setup leaves it out.
    """
    own = _OPENAI_URL if kind in {"openai", "openai-compatible"} else ""
    first, second = ((_text_or_none(url) or own).rstrip("/") for url in (one, other))
    return first == second


def _text_or_none(value: object) -> str | None:
    return str(value or "").strip() or None
